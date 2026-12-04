"""财经早/午/晚报采集、分类选稿、场次状态预算、调度与订阅工具。

每场执行：Prism 按 fin_report_config 检索 → 窗口资讯写入 fin_article →
category_report 选稿写入分类日报。FinDayReport 统一保存场次状态、生成预算和
搜索 checkpoint：pending → generating → generated → classified；失败置 failed。

调度默认关闭，固定场次只在获取分钟准入一次，failed 不自动重试，启动不补跑
错过的场次。订阅工具的 run_now 直接调用本文件的 collect_and_classify。

时间表（内容时间窗口 / 获取时间 / 推送时间）：
  早报 morning  前一日 18:00 ~ 当日 07:35   07:40 获取   08:00 推送
  午报 noon     当日 08:00 ~ 11:35         11:40 获取   12:00 推送
  晚报 evening  当日 12:00 ~ 17:35         17:40 获取   18:00 推送
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Any

from sqlalchemy import Column, Date, DateTime, Integer, SmallInteger, String, or_, select, text, update

from prism_ext.business_db import LONG_TEXT, Base
from prism_ext.database_providers import upsert
from prism_ext.ingest import (
    _classify_category,
    _get_session,
    _is_dup,
    _merge_article_content,
    _parse_publish_time,
    _url_hash,
    strip_source_from_title,
)
from prism_ext.tools import prism_search, search_circuit_open, source_type

logger = logging.getLogger(__name__)

REPORT_KINDS: dict[str, dict[str, Any]] = {
    "morning": {
        "name": "早报",
        "label": "早间资讯",
        "push_time": "08:00",
        "fetch_time": "07:40",
        "window_start_offset_hours": -6,
        "window_end": "07:35",
        "desc": "开盘前速览：政策面、资金面与隔夜要闻",
    },
    "noon": {
        "name": "午报",
        "label": "午间资讯",
        "push_time": "12:00",
        "fetch_time": "11:40",
        "window_start_offset_hours": None,
        "window_start": "08:00",
        "window_end": "11:35",
        "desc": "盘中回顾：上午市场表现与热点异动",
    },
    "evening": {
        "name": "晚报",
        "label": "晚间资讯",
        "push_time": "18:00",
        "fetch_time": "17:40",
        "window_start_offset_hours": None,
        "window_start": "12:00",
        "window_end": "17:35",
        "desc": "收盘复盘：全天要闻与明日展望",
    },
}


def _hm(kind: str, key: str) -> dtime:
    h, m = REPORT_KINDS[kind][key].split(":")
    return dtime(int(h), int(m))


def window_of(kind: str, day: date) -> tuple[datetime, datetime]:
    """计算某期日报的内容时间窗口。"""
    cfg = REPORT_KINDS[kind]
    end = datetime.combine(day, _hm(kind, "window_end"))
    if cfg.get("window_start_offset_hours") is not None:
        start = datetime.combine(day, dtime(0, 0)) + timedelta(hours=cfg["window_start_offset_hours"])
    else:
        start = datetime.combine(day, _hm(kind, "window_start"))
    return start, end


class FinDayReport(Base):
    __tablename__ = "fin_day_report"
    __table_args__ = {"comment": "日报场次状态、生成预算与搜索检查点"}

    report_date = Column(Date, primary_key=True, comment="日报日期")
    kind = Column(String(16), primary_key=True, comment="日报场次：morning/noon/evening")
    article_type = Column(SmallInteger, primary_key=True, default=1, comment="文章类型")
    status = Column(String(16), nullable=False, default="pending", comment="pending/generating/generated/classified/failed")
    error = Column(String(1024), nullable=False, default="", comment="最近一次失败原因")
    attempts = Column(Integer, nullable=False, default=0, comment="当天当场次已认领的生成尝试次数")
    active = Column(SmallInteger, nullable=False, default=0, comment="生成认领标志：1=已认领或执行中，0=未占用")
    last_attempt = Column(DateTime, nullable=True, comment="最近一次生成认领时间")
    cache_json = Column(LONG_TEXT, nullable=True, comment="搜索检查点缓存（已完成关键词及资讯）")
    started_at = Column(DateTime, nullable=True, comment="本次生成开始时间")
    finished_at = Column(DateTime, nullable=True, comment="本次生成结束时间")
    created_at = Column(DateTime, default=datetime.now, nullable=False, comment="创建时间")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False, comment="更新时间")


@contextmanager
def exclusive_lock(name: str, factory) -> Iterator[bool]:
    """MySQL 命名锁由独立连接持有，进程崩溃或连接断开时自动释放。"""
    with factory() as db:
        engine = db.get_bind()
    if engine.dialect.name != "mysql":
        yield True
        return

    database = engine.url.database or ""
    digest = hashlib.sha256(f"{database}\0{name}".encode()).hexdigest()[:24]
    lock_name = f"fin_report_{digest}"
    connection = engine.connect()
    try:
        acquired = connection.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}) == 1
        if not acquired:
            yield False
            return
        try:
            yield True
        finally:
            connection.scalar(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
    finally:
        connection.close()


def settings() -> tuple[int, int]:
    try:
        maximum = int(os.getenv("DAILY_REPORT_MAX_ATTEMPTS", "2"))
        delay = int(os.getenv("DAILY_REPORT_RETRY_SECONDS", "600"))
        if not 1 <= maximum <= 5 or not 60 <= delay <= 86400:
            raise ValueError
        return maximum, delay
    except ValueError:
        raise RuntimeError("日报预算配置无效：尝试次数须为 1–5，重试间隔须为 60–86400 秒") from None


def claim(
    kind: str,
    day: date,
    previous_status: str | None,
    factory,
    *,
    article_type: int = 1,
    now: datetime | None = None,
) -> dict:
    maximum, delay = settings()
    now = now or datetime.now()
    if previous_status == "generating":
        return {"ok": False, "reason": "generating", "error": "本期正在生成或上次生成已中断，请先核对运行状态"}
    table = FinDayReport.__table__
    with factory() as db:
        db.execute(
            upsert(
                table,
                {
                    "report_date": day,
                    "kind": kind,
                    "article_type": article_type,
                    "status": previous_status or "pending",
                    "attempts": 0,
                    "active": 0,
                },
                {"kind": kind},
                db.get_bind().dialect.name,
            )
        )
        changed = db.execute(
            update(table)
            .where(
                table.c.report_date == day,
                table.c.kind == kind,
                table.c.article_type == article_type,
                table.c.active == 0,
                table.c.attempts < maximum,
                or_(table.c.last_attempt.is_(None), table.c.last_attempt <= now - timedelta(seconds=delay)),
            )
            .values(
                attempts=table.c.attempts + 1,
                active=1,
                last_attempt=now,
                status="generating",
                error="",
                started_at=now,
                finished_at=None,
            )
        )
        row = db.execute(
            select(table).where(
                table.c.report_date == day,
                table.c.kind == kind,
                table.c.article_type == article_type,
            )
        ).mappings().one()
        db.commit()
        if not changed.rowcount:
            reason = "generating" if row["active"] else "attempt_limit" if row["attempts"] >= maximum else "retry_cooldown"
            return {"ok": False, "reason": reason, "attempts": row["attempts"], "error": "本期生成预算已用尽、任务正在运行或尚在重试冷却中"}
        return {"ok": True, "attempts": row["attempts"], "cache": json.loads(row["cache_json"]) if row["cache_json"] else {}}


def checkpoint(kind: str, day: date, cache: dict, factory, *, article_type: int = 1) -> None:
    with factory() as db:
        db.execute(
            update(FinDayReport)
            .where(
                FinDayReport.report_date == day,
                FinDayReport.kind == kind,
                FinDayReport.article_type == article_type,
            )
            .values(cache_json=json.dumps(cache, ensure_ascii=False))
        )
        db.commit()


def cached(kind: str, day: date, factory, *, article_type: int = 1) -> dict:
    with factory() as db:
        value = db.scalar(
            select(FinDayReport.cache_json).where(
                FinDayReport.report_date == day,
                FinDayReport.kind == kind,
                FinDayReport.article_type == article_type,
            )
        )
        return json.loads(value) if value else {}


def reset_lock(kind: str, day: date, factory, *, article_type: int = 1) -> None:
    """调用方须先持有当前场次的跨实例互斥锁，只释放持久认领标志。"""
    with factory() as db:
        db.execute(
            update(FinDayReport)
            .where(
                FinDayReport.report_date == day,
                FinDayReport.kind == kind,
                FinDayReport.article_type == article_type,
            )
            .values(active=0)
        )
        db.commit()


def finish(kind: str, day: date, factory, *, article_type: int = 1) -> None:
    with factory() as db:
        db.execute(
            update(FinDayReport)
            .where(
                FinDayReport.report_date == day,
                FinDayReport.kind == kind,
                FinDayReport.article_type == article_type,
            )
            .values(active=0)
        )
        db.commit()


def available_now(kind: str, now: datetime | None = None) -> bool:
    """该场次当前是否可生成：以服务器时间为准，须已过当天获取时间。"""
    now = now or datetime.now()
    return now >= datetime.combine(now.date(), _hm(kind, "fetch_time"))


def available_kinds(now: datetime | None = None) -> list[str]:
    """当前可生成的场次列表。"""
    return [kind for kind in REPORT_KINDS if available_now(kind, now)]


def _report_queries(kind: str) -> list[str]:
    from prism_ext import report_config

    with _get_session() as db:
        return report_config.get_list(db, f"report_queries_{kind}")


def _query_signature(queries: list[str]) -> str:
    serialized = json.dumps(queries, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


def _get_record(db, kind: str, day: date) -> FinDayReport | None:
    return db.get(FinDayReport, (day, kind, 1))


# ---------------------------------------------------------------------------
# 检索与入库 helper
# ---------------------------------------------------------------------------


def _collect_window_items(
    kind: str,
    day: date,
    *,
    cache: dict | None = None,
    queries: list[str] | None = None,
    on_progress=None,
) -> list[dict[str, Any]]:
    """按时间窗口检索并过滤资讯；关键词变化时重建内容检查点。"""
    start, end = window_of(kind, day)
    queries = queries if queries is not None else _report_queries(kind)
    cache = cache if cache is not None else {}
    signature = _query_signature(queries)
    if cache.get("query_signature") != signature:
        cache.clear()
        cache.update(items=[], completed_queries=[], query_signature=signature)
        if on_progress is not None:
            on_progress(cache)
    items: list[dict[str, Any]] = list(cache.get('items', []))
    completed = list(cache.get('completed_queries', []))
    seen_urls = {item['url'] for item in items}
    for q in queries:
        if q in completed:
            continue
        data = prism_search(
            q, count=10, query_rewrite=False, need_content=True,
            time_range="OneWeek" if start.date() != end.date() else "OneDay",
            sort_by="time",
        )
        if "error" in data:
            raise RuntimeError('搜索失败，本期剩余关键词已停止，避免无效重复请求')
        for r in (data.get("Result") or {}).get("WebResults") or []:
            if not isinstance(r, dict):
                continue
            url = r.get("Url") or ""
            if not url or url in seen_urls:
                continue
            pub = _parse_publish_time(r.get("PublishTime"))
            # 宽松窗口过滤：早于窗口起点、或晚于窗口终点 12 小时以上的丢弃
            # （无法解析的 PublishTime 解析为当前时间，自然在窗口附近）
            if pub < start or pub > end + timedelta(hours=12):
                continue
            seen_urls.add(url)
            items.append(
                {
                    "title": (r.get("Title") or "")[:120],
                    "summary": (r.get("Summary") or r.get("Snippet") or "")[:300],
                    "content": r.get("Content") or "",
                    "url": url,
                    "source": r.get("SiteName") or "",
                    "source_type": source_type(r.get("SourceType")),
                    "publish_time": pub.strftime("%Y-%m-%d %H:%M"),
                }
            )
        completed.append(q)
        cache.update(items=items, completed_queries=completed)
        if on_progress is not None:
            on_progress(cache)
    return items


def _ingest_window_items(items: list[dict[str, Any]], kind: str, day: date) -> dict[str, int]:
    """把本期窗口资讯同步进文章库（宏观/银行/基金/证券四分类，不洗稿）。

    保存标题/摘要/正文/出处；正文为空时拒绝入库。查重规则与主流水线一致
    （URL 哈希 + 近 N 天标题）。单条失败不影响整批。
    """
    stats = {"new": 0, "dup": 0, "fail": 0}
    if not items:
        return stats
    batch_no = f"RPT-{day:%Y%m%d}-{kind}"
    keyword = f"日报:{REPORT_KINDS[kind]['name']}"
    title_days = int(os.getenv("DEDUP_TITLE_DAYS") or "7")
    # 纯行情页/走势图落地页不是资讯，不入库（指数行情、个股报价页等）
    junk_pattern = re.compile(r"走势图|行情_|实时行情|最新价格|股票行情|报价_")

    db = _get_session()
    try:
        from prism_ext.ingest import FinArticle

        for it in items:
            try:
                url = it.get("url") or ""
                if not url:
                    stats["fail"] += 1
                    continue
                url_hash = _url_hash(url)
                title = strip_source_from_title(it.get("title") or "", it.get("source") or "")[:512]
                if not title or junk_pattern.search(title):
                    stats["fail"] += 1
                    continue
                summary = it.get("summary") or ""
                content = (it.get("content") or "").strip()
                duplicate = _is_dup(db, url_hash, title, title_days)
                if duplicate:
                    if duplicate == "url" and _merge_article_content(
                        db, url_hash, content=content, summary=summary, source_type=it.get("source_type") or "unknown"
                    ):
                        db.commit()
                        logger.info("补齐日报文章正文: url=%s", url)
                    stats["dup"] += 1
                    continue
                if not content:
                    stats["fail"] += 1
                    logger.warning("日报窗口资讯正文为空，跳过入库: url=%s", url)
                    continue
                article = FinArticle(
                    batch_no=batch_no,
                    keyword=keyword[:255],
                    title=title,
                    site_name=(it.get("source") or "")[:255],
                    source_type=source_type(it.get("source_type")),
                    source_url=url[:1024],
                    url_hash=url_hash,
                    snippet=summary[:1024],
                    summary=summary,
                    content=content,
                    publish_time=_parse_publish_time(it.get("publish_time")),
                    fetch_date=day,
                    rewritten=0,
                    article_type=1,
                    category=_classify_category(title, summary),
                )
                db.add(article)
                db.commit()
                stats["new"] += 1
            except Exception as e:  # noqa: BLE001 - 单条失败不影响整批
                stats["fail"] += 1
                logger.error("日报窗口资讯入库失败: url=%s, error=%s", it.get("url"), e)
                db.rollback()
    finally:
        db.close()
    logger.info("日报窗口资讯入库 kind=%s date=%s: 新增=%d 重复=%d 失败=%d", kind, day, stats["new"], stats["dup"], stats["fail"])
    return stats


# ---------------------------------------------------------------------------
# 生成主流程：检索 → 入文章库 → 场次状态 → 分类日报选稿
#
# 断点续跑语义（每一步断了都不走回头路）：
#   检索中崩溃   checkpoint 已落库，重试只搜剩余关键词
#   入库中崩溃   已入库条目靠 URL 哈希/标题查重跳过，不重复插入
#   generated    检索+入库已落库，重试直接从分类选稿续跑（_classify_only），
#                不重复检索/入库
#   选稿中崩溃   generate_category_reports 幂等（generated_at 覆盖候选即跳过）
#   僵死锁       持有当前场次的 MySQL 命名锁后复位 generating/active；
#                其他机器无法同时进入，锁连接崩溃后由 MySQL 自动释放
# ---------------------------------------------------------------------------

_in_flight: set[tuple[str, date]] = set()


def _reclaim_stale_lock(kind: str, day: date) -> bool:
    """持有跨实例互斥锁后复位遗留状态；SQLite 兼容路径仍用进程内在途集合。"""
    if (kind, day) in _in_flight:
        return False
    db = _get_session()
    try:
        rec = _get_record(db, kind, day)
        active = rec.active if rec else 0
        status = rec.status if rec else None
    finally:
        db.close()
    if active or status == "generating":
        logger.warning("检测到僵死的生成锁，复位后续跑 kind=%s date=%s", kind, day)
        reset_lock(kind, day, _get_session)
        return True
    return False


def _run_classification(kind: str, day: date) -> None:
    """分类日报选稿并把场次状态推进到 classified。"""
    from prism_ext import category_report

    db = _get_session()
    try:
        category_report.generate_category_reports(db, kind, day)
        rec = _get_record(db, kind, day)
        assert rec is not None
        rec.status = "classified"
        rec.error = ""
        rec.active = 0
        rec.finished_at = datetime.now()
        db.commit()
    finally:
        db.close()


def _classify_only(kind: str, day: date) -> dict[str, Any]:
    """status=generated 的续跑入口：只做分类选稿，不重复检索/入库。"""
    _reclaim_stale_lock(kind, day)
    admission = claim(kind, day, "generated", _get_session)
    if not admission['ok']:
        return {"kind": kind, **admission}
    _in_flight.add((kind, day))
    try:
        _run_classification(kind, day)
        return {"ok": True, "kind": kind, "status": "classified"}
    except Exception as e:  # noqa: BLE001
        logger.error("分类选稿续跑失败 kind=%s date=%s: %s", kind, day, e)
        db = _get_session()
        try:
            rec = _get_record(db, kind, day)
            if rec:
                rec.status = "failed"
                rec.error = str(e)[:1024]
                rec.active = 0
                rec.finished_at = datetime.now()
                db.commit()
        finally:
            db.close()
        return {"ok": False, "kind": kind, "error": str(e)[:300]}
    finally:
        _in_flight.discard((kind, day))
        finish(kind, day, _get_session)


def collect_and_classify(kind: str, day: date | None = None) -> dict[str, Any]:
    """生成一期日报；MySQL 命名锁保证多机下同日期同场次只有一个执行者。"""
    if kind not in REPORT_KINDS:
        return {"error": f"unknown kind: {kind}"}
    day = day or date.today()
    with exclusive_lock(f"report:{day:%Y-%m-%d}:{kind}", _get_session) as acquired:
        if not acquired:
            return {"ok": False, "kind": kind, "reason": "generating", "error": "本期正在其他实例生成"}
        return _collect_and_classify_locked(kind, day)


def _collect_and_classify_locked(kind: str, day: date) -> dict[str, Any]:
    """持有当前场次互斥锁后执行生成（幂等：已 classified 直接返回）。"""

    with _get_session() as db:
        rec = _get_record(db, kind, day)
        if rec and rec.status == "classified":
            return {"ok": True, "kind": kind, "status": "classified", "cached": True}
        previous_status = rec.status if rec else None

    if previous_status == "generated":
        # 检索与文章入库已落库，直接从分类选稿续跑
        return _classify_only(kind, day)

    if _reclaim_stale_lock(kind, day):
        # 僵死锁已复位：按全新一次尝试走认领（checkpoint 缓存仍会复用已完成关键词）
        previous_status = None
    queries = _report_queries(kind)
    cache = cached(kind, day, _get_session)
    cache_complete = (
        cache.get("query_signature") == _query_signature(queries)
        and all(q in cache.get('completed_queries', []) for q in queries)
    )
    if search_circuit_open() and not cache_complete:
        return {"ok": False, "kind": kind, "reason": "search_circuit_open", "error": "搜索服务故障冷却中，本次未请求上游"}
    admission = claim(kind, day, previous_status, _get_session)
    if not admission['ok']:
        return {"kind": kind, **admission}
    cache = admission['cache']
    _in_flight.add((kind, day))
    try:
        items = _collect_window_items(kind, day, cache=cache, queries=queries,
                                      on_progress=lambda value: checkpoint(kind, day, value, _get_session))
        if len(items) < 3:
            raise RuntimeError(f"窗口内检索结果过少（{len(items)} 条）")

        ingest_stats = _ingest_window_items(items, kind, day)

        db = _get_session()
        try:
            rec = _get_record(db, kind, day)
            assert rec is not None
            rec.status = "generated"
            rec.error = ""
            db.commit()
        finally:
            db.close()

        # 分类日报选稿（候选不足时内部会定向补抓）；失败置 failed，检索 checkpoint 已落库不重搜
        _run_classification(kind, day)
        logger.info("日报采集分类完成 kind=%s date=%s ingest=%s", kind, day, ingest_stats)
        return {"ok": True, "kind": kind, "status": "classified", "ingest": ingest_stats}
    except Exception as e:  # noqa: BLE001
        logger.error("日报采集分类失败 kind=%s date=%s: %s", kind, day, e)
        db = _get_session()
        try:
            rec = _get_record(db, kind, day)
            if rec:
                rec.status = "failed"
                rec.error = str(e)[:1024]
                rec.active = 0
                rec.finished_at = datetime.now()
                db.commit()
        finally:
            db.close()
        return {"ok": False, "kind": kind, "error": str(e)[:300]}
    finally:
        _in_flight.discard((kind, day))
        finish(kind, day, _get_session)


# ---------------------------------------------------------------------------
# 定时调度（固定场次只在获取分钟准入一次；failed 不自动重试；不补跑错过场次）
# ---------------------------------------------------------------------------

_scheduler_started = False
_last_retry_minute: int | None = None
_scheduler_started_at: datetime | None = None


def _should_run_report_slot(fetch_at: datetime) -> bool:
    return _scheduler_started_at is None or fetch_at >= _scheduler_started_at


def _should_generate_report(status: str | None, fetch_at: datetime, now: datetime) -> bool:
    """Only admit an unattempted slot in its fixed minute; never retry failed slots."""
    return (
        status in (None, "pending")
        and fetch_at <= now < fetch_at + timedelta(minutes=1)
        and _should_run_report_slot(fetch_at)
    )


def _tick() -> None:
    """多机调度互斥：同一拍只由一个实例执行生成与订阅推送。"""
    with exclusive_lock("scheduler-tick", _get_session) as acquired:
        if not acquired:
            return
        _tick_locked()


def _tick_locked() -> None:
    global _last_retry_minute
    now = datetime.now()
    today = now.date()
    for kind in REPORT_KINDS:
        fetch_at = datetime.combine(today, _hm(kind, "fetch_time"))
        db = _get_session()
        try:
            rec = _get_record(db, kind, today)
            status = rec.status if rec else None
        finally:
            db.close()

        if now >= fetch_at:
            if _should_generate_report(status, fetch_at, now):
                logger.info("Scheduled report slot kind=%s", kind)
                collect_and_classify(kind, today)
            # 用户推送只消费分类日报内容，不读取场次执行状态
            from prism_ext import subscription

            db = _get_session()
            try:
                if now >= subscription.prepare_at(kind, today):
                    subscription.prepare_slot_tasks(db, kind, today)
                if now >= subscription.push_at(kind, today):
                    subscription.dispatch_slot_push(db, kind, today)
            finally:
                db.close()
    from prism_ext import subscription

    if now.minute % 15 == 0 and _last_retry_minute != now.minute:
        _last_retry_minute = now.minute
        db = _get_session()
        try:
            subscription.retry_failed_pushes(db)
        finally:
            db.close()


def _loop() -> None:
    while True:
        try:
            _tick()
        except Exception as e:  # noqa: BLE001
            logger.error("日报调度 tick 异常: %s", e)
        time.sleep(30)


def start_scheduler() -> None:
    """幂等启动后台调度线程；启动前已经错过的场次不自动补跑。"""
    global _scheduler_started, _scheduler_started_at
    if os.getenv('DAILY_REPORT_SCHEDULER_ENABLED', 'false').strip().lower() not in ('true', '1', 'yes'):
        logger.info('本实例已关闭财经日报定时调度')
        return
    if _scheduler_started:
        return
    _scheduler_started = True
    _scheduler_started_at = datetime.now()
    t = threading.Thread(target=_loop, name="daily-report-scheduler", daemon=True)
    t.start()
    logger.info("早/午/晚报调度器已启动")



from langchain.tools import tool  # noqa: E402


@tool("report_subscription", parse_docstring=True)
def report_subscription_tool(action: str, kind: str = "") -> str:
    """Manage per-user daily report subscriptions. The product only has three fixed slots.

    Slots are morning 早报(08:00), noon 午报(12:00), and evening 晚报(18:00);
    custom times are not supported. Use this when the user wants to subscribe,
    unsubscribe, check subscription/today's status, or trigger a report now.

    When the user's request names a specific slot, use action="run_now" instead of
    web_search. Before the slot's fetch time, return the too_early error and tell
    the user; do not work around the server-time gate by searching.

    Args:
        action: One of "list" (查看订阅与今日状态), "enable" (订阅某场次), "disable" (取消订阅某场次), "run_now" (立即生成并推送某场次，受服务器时间闸门约束).
        kind: Required for enable/disable/run_now. One of "morning" / "noon" / "evening". If the user asks for any other time or a custom schedule, do NOT call with a made-up kind — reply that only the three fixed slots are available.
    """
    action = (action or "list").strip().lower()
    kind = (kind or "").strip().lower()

    if action == "list":
        from prism_ext import subscription

        try:
            user_id, external_user_id, gateway_user_id = subscription.current_user()
        except PermissionError as exc:
            return json.dumps({"error": "unauthorized", "message": str(exc)}, ensure_ascii=False)
        with _get_session() as db:
            row = subscription.get_subscription(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)
            subscription_data = subscription._data(row)
            reports = {r["key"]: r for r in subscription.today_reports(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)["items"]}
        lines = []
        for report_kind, cfg in REPORT_KINDS.items():
            subscribed = bool(subscription_data and subscription_data["enabled"] and report_kind in subscription_data["kinds"])
            report = reports.get(report_kind, {})
            lines.append(
                f"- {cfg['name']}（每天 {cfg['push_time']} 推送）：{'✅ 已订阅' if subscribed else '❌ 未订阅'}"
                f"；今日状态：{'已更新' if report.get('display_status') == 'updated' else '待更新'}"
            )
        detail = "\n".join(lines)
        if subscription_data and subscription_data["enabled"]:
            detail += f"\n关注栏目：{'、'.join(subscription_data['categories'])}"
        return json.dumps({"subscription": subscription_data, "detail": detail}, ensure_ascii=False)

    if action in ("enable", "disable", "run_now"):
        from prism_ext import subscription as subscription_mod

        if kind not in REPORT_KINDS:
            return json.dumps(
                {
                    "error": "invalid_kind",
                    "message": "只支持三个固定场次：morning 早报(08:00) / noon 午报(12:00) / evening 晚报(18:00)，不支持自定义时间。",
                },
                ensure_ascii=False,
            )
        cfg = REPORT_KINDS[kind]
        if action == "run_now":
            try:
                user_id, external_user_id, gateway_user_id = subscription_mod.current_user()
            except PermissionError as exc:
                return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)
            if not available_now(kind):
                avail = available_kinds()
                avail_text = "、".join(REPORT_KINDS[item]["name"] for item in avail) or "暂无（最早 07:40 早报获取）"
                return json.dumps(
                    {
                        "ok": False,
                        "error": "too_early",
                        "message": f"现在是 {datetime.now():%H:%M}，{cfg['name']}要到 {cfg['fetch_time']} 才获取内容（内容窗口 {cfg.get('window_start', '前一日18:00')} 起），现在生成没有内容。当前可生成的场次：{avail_text}。",
                    },
                    ensure_ascii=False,
                )
            result = collect_and_classify(kind)
            if result.get("ok"):
                with _get_session() as db:
                    try:
                        report = subscription_mod.report_content(db, user_id, kind, date.today(), external_user_id=external_user_id, gateway_user_id=gateway_user_id)
                    except (LookupError, ValueError) as exc:
                        return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)
                return json.dumps({"ok": True, "message": f"{cfg['name']}已生成并推送", "report": report["report"]}, ensure_ascii=False)
            return json.dumps({"ok": False, "message": f"{cfg['name']}生成失败：{result.get('error', '未知原因')}"}, ensure_ascii=False)
        try:
            user_id, external_user_id, gateway_user_id = subscription_mod.current_user()
            with _get_session() as db:
                row = subscription_mod.get_subscription(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)
                current = subscription_mod._data(row) or {
                    "categories": list(subscription_mod.CATEGORY_NAME),
                    "kinds": list(subscription_mod.KIND_META),
                    "enabled": False,
                }
                kinds = set(current["kinds"])
                if action == "enable":
                    kinds.add(kind)
                else:
                    kinds.discard(kind)
                if kinds:
                    data = subscription_mod.save_subscription(
                        db,
                        user_id,
                        external_user_id,
                        gateway_user_id,
                        current["categories"],
                        sorted(kinds),
                    )
                else:
                    data = subscription_mod.cancel_subscription(
                        db,
                        user_id,
                        external_user_id=external_user_id,
                        gateway_user_id=gateway_user_id,
                    )
            if data is None:
                return json.dumps({"ok": False, "message": "当前没有订阅"}, ensure_ascii=False)
        except (PermissionError, ValueError) as exc:
            return json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False)
        return json.dumps(
            {
                "ok": True,
                "subscription": data,
                "message": f"已{'订阅' if action == 'enable' else '取消订阅'}{cfg['name']}（每天 {cfg['push_time']} 推送）",
            },
            ensure_ascii=False,
        )

    return json.dumps({"error": "invalid_action", "message": "action 只能是 list/enable/disable/run_now"}, ensure_ascii=False)
