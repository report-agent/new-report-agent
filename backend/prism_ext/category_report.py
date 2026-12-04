"""财经早/午/晚分类日报：生成、首页卡片与文章列表组装。"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, Column, Date, DateTime, Integer, SmallInteger, String, delete, select
from sqlalchemy.orm import Session

from prism_ext.business_db import Base
from prism_ext.ingest import FinArticle
from prism_ext.provenance import source_type
from prism_ext.subscription import CATEGORY_NAME, KIND_META, get_subscription, report_window

logger = logging.getLogger(__name__)


class FinDayCategoryReport(Base):
    """某天某场次某栏目的分类日报。"""

    __tablename__ = "fin_day_category_report"

    id = Column(Integer, primary_key=True, autoincrement=True)
    article_type = Column(SmallInteger, default=1, nullable=False)
    report_date = Column(Date, nullable=False)
    kind = Column(String(16), nullable=False)
    category_key = Column("category", String(32), nullable=False)
    generated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)


class FinDayCategoryReportArticle(Base):
    """分类日报与文章的展示关系，sort_no 是权威顺序。"""

    __tablename__ = "fin_day_category_report_article"

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    report_id = Column(Integer, nullable=False)
    article_id = Column(Integer, nullable=False)
    sort_no = Column(SmallInteger, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


def _article_item(article: FinArticle) -> dict[str, Any]:
    return {
        "id": article.id,
        "article_id": article.id,
        "category_key": article.category,
        "category": CATEGORY_NAME[article.category],
        "title": article.title,
        "summary": article.summary or article.snippet or "",
        "url": article.source_url,
        "source": article.site_name,
        "source_type": source_type(article.source_type),
        "publish_time": article.publish_time.strftime("%Y-%m-%d %H:%M:%S"),
        "content_available": bool(str(article.content or "").strip()),
    }


_KIND_QUERY_TIMING = {"morning": "盘前", "noon": "午间", "evening": "午后"}


def _candidate_articles(
    db: Session,
    category: str,
    start: datetime,
    end: datetime,
    limit: int,
) -> list[FinArticle]:
    return db.scalars(
        select(FinArticle)
        .where(
            FinArticle.article_type == 1,
            FinArticle.is_deleted == 0,
            FinArticle.category == category,
            FinArticle.publish_time >= start,
            FinArticle.publish_time < end,
        )
        .order_by(FinArticle.publish_time.desc(), FinArticle.id.desc())
        .limit(limit)
    ).all()


def _supplement_candidates(
    db: Session,
    category: str,
    kind: str,
    day: date,
    start: datetime,
    end: datetime,
    limit: int,
) -> list[FinArticle]:
    from prism_ext import report_config
    from prism_ext.ingest import ingest_keyword

    articles = _candidate_articles(db, category, start, end, limit)
    for term in report_config.get_list(db, f"category_queries_{category}"):
        keyword = f"{day:%Y年%m月%d日} {_KIND_QUERY_TIMING[kind]} {term}"
        stats = ingest_keyword(keyword, count=10)
        if stats.get("error"):
            logger.warning("分类补抓停止 category=%s keyword=%s error=%s", category, keyword, stats["error"])
            break
        db.expire_all()
        articles = _candidate_articles(db, category, start, end, limit)
        if len(articles) >= 3:
            break
    return articles


def _select_articles(category: str, articles: list[FinArticle], scores: dict[int, int | None] | None = None) -> list[FinArticle]:
    """质量分高者优先；同分按发布时间、ID 倒序，未评分排在最后，取前 5 篇。"""
    scores = scores or {}

    def rank(article: FinArticle) -> tuple[bool, int, datetime, int]:
        score = scores.get(article.id)
        return (score is not None, score if score is not None else -1, article.publish_time, article.id)

    return sorted(articles, key=rank, reverse=True)[:5]


def _quality_map(db: Session, articles: list[FinArticle]) -> dict[int, int | None]:
    """重新读取候选的质量分（评分在独立提交后落库，避免 ORM 过期属性）。"""
    if not articles:
        return {}
    rows = db.execute(
        select(FinArticle.id, FinArticle.quality_score).where(FinArticle.id.in_([a.id for a in articles]))
    ).all()
    return {row.id: row.quality_score for row in rows}


def generate_category_reports(db: Session, kind: str, day: date) -> dict:
    """按场次窗口生成四类日报，每类3至5篇；无新文章时保留已有选文。"""
    if kind not in KIND_META:
        raise ValueError("无效日报场次")
    start, end = report_window(kind, day)
    candidate_limit = max(5, min(int(os.getenv("REPORT_CATEGORY_CANDIDATE_LIMIT") or "20"), 50))
    grouped: dict[str, list[FinArticle]] = {}
    for category in CATEGORY_NAME:
        articles = _candidate_articles(db, category, start, end, candidate_limit)
        if len(articles) < 3:
            logger.info("分类候选不足，开始定向补抓 category=%s kind=%s candidates=%d", category, kind, len(articles))
            articles = _supplement_candidates(db, category, kind, day, start, end, candidate_limit)
        grouped[category] = articles

    # 质量评分开关在 fin_report_config 表里，即时生效；失败不阻断选稿（NULL 由选稿兜底）
    all_candidates = [a for articles in grouped.values() for a in articles]
    from prism_ext import report_config

    if report_config.get_bool(db, "quality_scoring_enabled"):
        try:
            from prism_ext import quality

            quality.ensure_scored(
                db,
                all_candidates,
                batch_size=report_config.get_int(db, "quality_score_batch", default=15, lo=1, hi=30),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("质量评分失败，按未评分继续选稿 kind=%s date=%s: %s", kind, day, exc)
    else:
        logger.info("质量评分已关闭（fin_report_config.quality_scoring_enabled=false）kind=%s date=%s", kind, day)
    scores = _quality_map(db, all_candidates)

    generated = []
    try:
        for category, articles in grouped.items():
            report = db.scalar(
                select(FinDayCategoryReport).where(
                    FinDayCategoryReport.article_type == 1,
                    FinDayCategoryReport.report_date == day,
                    FinDayCategoryReport.kind == kind,
                    FinDayCategoryReport.category_key == category,
                )
            )
            if len(articles) < 3:
                if report is not None:
                    db.execute(delete(FinDayCategoryReportArticle).where(FinDayCategoryReportArticle.report_id == report.id))
                    db.delete(report)
                continue

            candidate_ids = {article.id for article in articles}
            relations = db.scalars(
                select(FinDayCategoryReportArticle)
                .where(FinDayCategoryReportArticle.report_id == report.id)
                .order_by(FinDayCategoryReportArticle.sort_no)
            ).all() if report is not None else []
            latest_created_at = max(article.created_at or article.publish_time for article in articles)
            if (
                report is not None
                and report.generated_at is not None
                and report.generated_at >= latest_created_at
                and 3 <= len(relations) <= 5
                and all(relation.article_id in candidate_ids for relation in relations)
            ):
                generated.append(report.id)
                continue

            selected = _select_articles(category, articles, scores)
            if report is None:
                report = FinDayCategoryReport(article_type=1, report_date=day, kind=kind, category_key=category)
                db.add(report)
                db.flush()
            report.generated_at = datetime.now()
            db.execute(delete(FinDayCategoryReportArticle).where(FinDayCategoryReportArticle.report_id == report.id))
            db.add_all(
                FinDayCategoryReportArticle(report_id=report.id, article_id=article.id, sort_no=index)
                for index, article in enumerate(selected, 1)
            )
            generated.append(report.id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"kind": kind, "report_date": f"{day:%Y-%m-%d}", "generated": len(generated), "category_report_ids": generated}


def _report_ids_with_articles(db: Session, reports: list[FinDayCategoryReport]) -> list[int]:
    if not reports:
        return []
    ids = [row.id for row in reports]
    valid = db.scalars(
        select(FinDayCategoryReportArticle.report_id)
        .join(FinArticle, FinArticle.id == FinDayCategoryReportArticle.article_id)
        .where(FinDayCategoryReportArticle.report_id.in_(ids), FinArticle.is_deleted == 0)
        .distinct()
    ).all()
    return [row_id for row_id in ids if row_id in set(valid)]


def latest_reports(db: Session, kind: str, day: date, categories: list[str]) -> list[FinDayCategoryReport]:
    """读取该场次最近一天有有效文章的分类日报；当天无内容回退历史日期。"""
    if kind not in KIND_META or not categories:
        return []
    dates = db.scalars(
        select(FinDayCategoryReport.report_date)
        .where(
            FinDayCategoryReport.article_type == 1,
            FinDayCategoryReport.kind == kind,
            FinDayCategoryReport.report_date <= day,
            FinDayCategoryReport.category_key.in_(categories),
        )
        .distinct()
        .order_by(FinDayCategoryReport.report_date.desc())
    ).all()
    for content_day in dates:
        reports = db.scalars(
            select(FinDayCategoryReport).where(
                FinDayCategoryReport.article_type == 1,
                FinDayCategoryReport.report_date == content_day,
                FinDayCategoryReport.kind == kind,
                FinDayCategoryReport.category_key.in_(categories),
            )
        ).all()
        reports.sort(key=lambda row: (list(CATEGORY_NAME).index(row.category_key), row.id))
        if _report_ids_with_articles(db, reports):
            return reports
    return []


def latest_headline(db: Session, reports: list[FinDayCategoryReport]) -> str:
    """取这组分类日报里最新一篇文章标题作为首页卡片标题。"""
    ids = [row.id for row in reports]
    if not ids:
        return ""
    article = db.scalar(
        select(FinArticle)
        .join(FinDayCategoryReportArticle, FinDayCategoryReportArticle.article_id == FinArticle.id)
        .where(FinDayCategoryReportArticle.report_id.in_(ids), FinArticle.is_deleted == 0)
        .order_by(FinArticle.publish_time.desc(), FinArticle.id.desc())
        .limit(1)
    )
    return article.title if article else ""


def sections_for_reports(db: Session, reports: list[FinDayCategoryReport]) -> list[dict[str, Any]]:
    """按固定栏目顺序组装日报咨询列表。"""
    by_id = {row.id: row for row in reports}
    relations = db.scalars(
        select(FinDayCategoryReportArticle)
        .where(FinDayCategoryReportArticle.report_id.in_(by_id))
        .order_by(FinDayCategoryReportArticle.report_id.asc(), FinDayCategoryReportArticle.sort_no.asc())
    ).all()
    article_ids = [row.article_id for row in relations]
    articles = {
        row.id: row
        for row in db.scalars(select(FinArticle).where(FinArticle.id.in_(article_ids), FinArticle.is_deleted == 0)).all()
    }
    grouped: dict[str, list[dict[str, Any]]] = {key: [] for key in CATEGORY_NAME}
    for relation in relations:
        report = by_id.get(relation.report_id)
        article = articles.get(relation.article_id)
        if report is None or article is None or report.category_key not in grouped:
            continue
        grouped[report.category_key].append(_article_item(article))
    return [
        {"category_key": key, "category": CATEGORY_NAME[key], "items": items}
        for key, items in grouped.items()
        if items
    ]


def articles_response(db: Session, report_ids: list[int]) -> dict:
    """根据分类日报 IDs 返回日报咨询页数据。"""
    if not report_ids:
        raise ValueError("请提供有效分类日报 ID")
    reports = db.scalars(select(FinDayCategoryReport).where(FinDayCategoryReport.id.in_(report_ids))).all()
    found = {row.id for row in reports}
    missing = [row_id for row_id in report_ids if row_id not in found]
    if missing:
        raise LookupError(f"分类日报不存在：{','.join(map(str, missing))}")
    keys = {(row.article_type, row.kind, row.report_date) for row in reports}
    if len(keys) != 1:
        raise ValueError("只能选择同一天的同一场分类日报")
    _, kind, report_date = next(iter(keys))
    sections = sections_for_reports(db, reports)
    if not sections:
        raise LookupError("分类日报暂无有效文章")
    return {
        "kind": kind,
        "title": f"财经日报·{KIND_META[kind]['name']}",
        "report_date": f"{report_date:%Y-%m-%d}",
        "content_report_date": f"{report_date:%Y-%m-%d}",
        "cached": report_date < date.today(),
        "sections": sections,
    }


def today_cards(
    db: Session,
    user_id: str,
    now: datetime,
    external_user_id: str = "",
    gateway_user_id: str = "",
) -> dict:
    """首页卡片：订阅用户按订阅栏目过滤，未订阅用户读取全部公共栏目。"""
    day = now.date()
    subscription = get_subscription(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)
    subscribed = bool(subscription and subscription.enabled == 1)
    kinds = subscription.kinds.split(",") if subscribed else list(KIND_META)
    categories = subscription.categories.split(",") if subscribed else list(CATEGORY_NAME)
    items = []
    for kind in kinds:
        meta = KIND_META[kind]
        reports = latest_reports(db, kind, day, categories)
        content_day = reports[0].report_date if reports else None
        headline = latest_headline(db, reports) if reports else ""
        start, end = report_window(kind, day)
        items.append(
            {
                "key": kind,
                "kind": kind,
                "name": meta["name"],
                "label": meta["label"],
                "desc": meta["desc"],
                "time": meta["push_time"],
                "fetch_time": end.strftime("%H:%M"),
                "push_time": meta["push_time"],
                "window": f"{start:%m-%d %H:%M} ~ {end:%m-%d %H:%M}",
                "report_date": f"{day:%Y-%m-%d}",
                "content_report_date": f"{content_day:%Y-%m-%d}" if content_day else None,
                "cached": bool(content_day and content_day < day),
                "display_status": "updated" if content_day == day else "pending",
                "headline": headline,
                "category_report_ids": [row.id for row in reports],
                "source": "subscription" if subscribed else "category_report",
                "status": "published" if content_day else "pending",
                "is_published": bool(content_day),
                "share_url": "",
                "image_url": "",
            }
        )
    return {"report_date": f"{day:%Y-%m-%d}", "subscription_enabled": subscribed, "items": items}
