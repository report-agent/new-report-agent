"""按当前登录用户订阅栏目和场次组装分类日报，并生成 App 推送任务。"""

from __future__ import annotations

import logging
import os
import random
from datetime import date, datetime, time, timedelta
from urllib.parse import urlsplit

from sqlalchemy import Column, Date, DateTime, ForeignKey, Integer, SmallInteger, String, UniqueConstraint, select
from sqlalchemy.orm import Session

from prism_ext.business_db import Base
from prism_ext.identity import FinUser  # noqa: F401 -- register account FK target before isolated create_all

logger = logging.getLogger(__name__)

CATEGORY_NAME = {"macro": "宏观", "bank": "银行", "ins": "基金", "sec": "证券"}
KIND_META = {
    "morning": {"name": "早报", "label": "早间资讯", "prepare_time": "07:50", "push_time": "08:00", "desc": "开盘前速览：政策面、资金面与隔夜要闻"},
    "noon": {"name": "午报", "label": "午间资讯", "prepare_time": "11:50", "push_time": "12:00", "desc": "盘中回顾：上午市场表现与热点异动"},
    "evening": {"name": "晚报", "label": "晚间资讯", "prepare_time": "17:50", "push_time": "18:00", "desc": "收盘复盘：全天要闻与明日展望"},
}
_SHORT_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class FinSubscription(Base):
    __tablename__ = "fin_subscription"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(36), ForeignKey("fin_user.id"), unique=True, index=True, nullable=False, comment="fin_user UUID")
    categories = Column(String(128), nullable=False)
    kinds = Column(String(32), nullable=False)
    enabled = Column(SmallInteger, default=1, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=True)


class FinPushTask(Base):
    """个人推送发送记录：不存文章内容，只保存分类日报关联、链接和短码。"""

    __tablename__ = "fin_push_task"
    __table_args__ = (UniqueConstraint("user_id", "kind", "report_date", name="uq_push_task_user_kind_date"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(36), ForeignKey("fin_user.id"), index=True, nullable=False)
    kind = Column(String(10), nullable=False)
    report_date = Column(Date, index=True, nullable=False)
    category_report_ids = Column(String(512), default="", nullable=False)
    title = Column(String(255), default="", nullable=False)
    url = Column(String(1024), default="", nullable=False)
    short_code = Column(String(32), default="", unique=True, nullable=False)
    status = Column(String(10), default="pending", nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    error_msg = Column(String(500), default="", nullable=False)
    sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=True)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=True)


def current_user() -> tuple[str, str, str]:
    """Return internal UUID, platform subject and compatibility UUID."""
    from prism_ext.identity import current_user_id, platform_identity

    user_id = current_user_id()
    identity = platform_identity(user_id)
    return user_id, str(identity["id"] if identity else ""), user_id


def _at(day: date, value: str) -> datetime:
    hour, minute = value.split(":")
    return datetime.combine(day, time(int(hour), int(minute)))


def report_window(kind: str, day: date) -> tuple[datetime, datetime]:
    from prism_ext.daily_report import window_of

    start, _ = window_of(kind, day)
    return start, _at(day, "07:40" if kind == "morning" else "11:40" if kind == "noon" else "17:40")


def push_at(kind: str, day: date) -> datetime:
    return _at(day, KIND_META[kind]["push_time"])


def prepare_at(kind: str, day: date) -> datetime:
    return _at(day, KIND_META[kind]["prepare_time"])


def _data(row: FinSubscription | None) -> dict | None:
    if row is None:
        return None
    return {
        "user_id": row.user_id,
        "categories": [value for value in row.categories.split(",") if value],
        "kinds": [value for value in row.kinds.split(",") if value],
        "enabled": bool(row.enabled),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def options() -> dict:
    return {
        "categories": [{"key": key, "name": name} for key, name in CATEGORY_NAME.items()],
        "kinds": [{"key": key, **meta} for key, meta in KIND_META.items()],
    }


def get_subscription(
    db: Session,
    user_id: str,
    external_user_id: str = "",
    gateway_user_id: str = "",
) -> FinSubscription | None:
    """Ownership is exclusively the internal UUID; legacy hints never widen it."""
    return db.scalar(select(FinSubscription).where(FinSubscription.user_id == user_id))


def save_subscription(
    db: Session,
    user_id: str,
    external_user_id: str,
    gateway_user_id: str,
    categories: list[str],
    kinds: list[str],
) -> dict:
    categories = list(dict.fromkeys(categories))
    kinds = list(dict.fromkeys(kinds))
    if not categories or any(value not in CATEGORY_NAME for value in categories):
        raise ValueError("请至少选择一个有效资讯栏目")
    if not kinds or any(value not in KIND_META for value in kinds):
        raise ValueError("请至少选择一个有效推送场次")

    row = get_subscription(db, user_id)
    if row is None:
        row = FinSubscription(user_id=user_id)
        db.add(row)

    row.categories = ",".join(categories)
    row.kinds = ",".join(kinds)
    row.enabled = 1
    db.commit()
    db.refresh(row)
    return _data(row)  # type: ignore[return-value]


def cancel_subscription(
    db: Session,
    user_id: str,
    external_user_id: str = "",
    gateway_user_id: str = "",
) -> dict | None:
    row = get_subscription(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)
    if row is None:
        return None
    row.enabled = 0
    db.query(FinPushTask).filter(FinPushTask.user_id == row.user_id, FinPushTask.status == "pending").update({"status": "cancelled"}, synchronize_session=False)
    db.commit()
    db.refresh(row)
    return _data(row)


def _new_short_code(db: Session) -> str:
    for _ in range(20):
        code = "".join(random.SystemRandom().choices(_SHORT_CODE_ALPHABET, k=10))
        if db.scalar(select(FinPushTask.id).where(FinPushTask.short_code == code).limit(1)) is None:
            return code
    raise RuntimeError("短码生成冲突，请重试")


def _report_url(code: str) -> str:
    base = (os.getenv("FRONTEND_BASE_URL") or os.getenv("SHARE_BASE_URL") or "").rstrip("/")
    return f"{base}/#/report/{code}" if base else f"/#/report/{code}"


def _short_url(task: FinPushTask) -> str:
    base = (os.getenv("PUSH_SHORT_BASE_URL") or "").rstrip("/")
    if not base and task.url:
        parsed = urlsplit(task.url)
        if parsed.scheme and parsed.netloc:
            base = f"{parsed.scheme}://{parsed.netloc}"
    return f"{base}/pushadd/{task.short_code}" if base else f"/pushadd/{task.short_code}"


def prepare_slot_tasks(db: Session, kind: str, day: date) -> dict:
    """按订阅过滤分类日报，生成一用户一场次一天的推送任务。"""
    from prism_ext import category_report

    if kind not in KIND_META:
        raise ValueError("无效日报场次")
    rows = db.scalars(select(FinSubscription).where(FinSubscription.enabled == 1)).all()
    prepared = skipped = 0
    for row in rows:
        categories = row.categories.split(",")
        if kind not in row.kinds.split(","):
            continue
        task = db.scalar(select(FinPushTask).where(FinPushTask.user_id == row.user_id, FinPushTask.kind == kind, FinPushTask.report_date == day))
        if task is not None and task.status != "cancelled":
            skipped += 1
            continue
        reports = category_report.latest_reports(db, kind, day, categories)
        if not reports:
            reports = category_report.latest_reports(db, kind, day - timedelta(days=1), categories)
        if not reports:
            skipped += 1
            continue
        short_code = task.short_code if task is not None and task.short_code else _new_short_code(db)
        if task is None:
            task = FinPushTask(user_id=row.user_id, kind=kind, report_date=day)
            db.add(task)
        task.category_report_ids = ",".join(str(report.id) for report in reports)
        task.title = f"财经日报·{KIND_META[kind]['name']}（{day.month}月{day.day}日）"
        task.url = _report_url(short_code)
        task.short_code = short_code
        task.status = "pending"
        task.attempts = 0
        task.error_msg = ""
        task.sent_at = None
        db.commit()
        prepared += 1
    return {"kind": kind, "report_date": f"{day:%Y-%m-%d}", "prepared": prepared, "skipped": skipped}


def _send(db: Session, tasks: list[FinPushTask]) -> dict:
    sent = failed = 0
    for task in tasks:
        try:
            from prism_ext.identity import FinUser
            account = db.get(FinUser, task.user_id)
            if account is None or account.status != "active" or account.platform != "hzy" or not account.external_user_id:
                raise RuntimeError("用户未绑定内部平台身份")
            short_url = _short_url(task)
            if (os.getenv("PUSH_PROVIDER") or "log").lower() == "log":
                logger.info("[LogPush] user=%s task=%s title=%s url=%s", task.user_id, task.id, task.title, short_url)
            else:
                from app.gateway.hc_agent_client import call_open_api

                call_open_api(
                    "/api/push/oneByUserId",
                    {
                        "userId": account.external_user_id,
                        "title": task.title,
                        "content": f"{KIND_META[task.kind]['desc']}\n点击查看完整日报 ›",
                        "routeType": "1",
                        "url": short_url,
                    },
                )
            task.status = "sent"
            task.sent_at = datetime.now()
            task.error_msg = ""
            sent += 1
        except Exception as exc:  # noqa: BLE001 - 单用户失败不阻断其他任务
            task.status = "failed"
            task.error_msg = str(exc)[:500]
            failed += 1
        task.attempts = (task.attempts or 0) + 1
        db.commit()
    return {"sent": sent, "failed": failed}


def dispatch_slot_push(db: Session, kind: str, day: date) -> dict:
    tasks = db.scalars(select(FinPushTask).where(FinPushTask.kind == kind, FinPushTask.report_date == day, FinPushTask.status == "pending").order_by(FinPushTask.id)).all()
    return {"kind": kind, "report_date": f"{day:%Y-%m-%d}", **_send(db, tasks)}


def retry_failed_pushes(db: Session) -> dict:
    cutoff = datetime.now() - timedelta(minutes=15)
    tasks = db.scalars(select(FinPushTask).where(FinPushTask.status == "failed", FinPushTask.attempts < 3, FinPushTask.updated_at <= cutoff)).all()
    return {"retried": len(tasks), **_send(db, tasks)}


def get_task_by_code(db: Session, code: str) -> FinPushTask | None:
    return db.scalar(select(FinPushTask).where(FinPushTask.short_code == code))


def today_reports(
    db: Session,
    user_id: str,
    now: datetime | None = None,
    external_user_id: str = "",
    gateway_user_id: str = "",
) -> dict:
    from prism_ext import category_report

    return category_report.today_cards(
        db,
        user_id,
        now or datetime.now(),
        external_user_id=external_user_id,
        gateway_user_id=gateway_user_id,
    )


def report_content(
    db: Session,
    user_id: str,
    kind: str,
    day: date,
    now: datetime | None = None,
    external_user_id: str = "",
    gateway_user_id: str = "",
) -> dict:
    """按用户订阅读取分类日报；未订阅读取全部公共栏目。"""
    from prism_ext import category_report

    if kind not in KIND_META:
        raise ValueError("无效日报场次")
    subscription = get_subscription(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)
    subscribed = bool(subscription and subscription.enabled == 1)
    categories = subscription.categories.split(",") if subscribed else list(CATEGORY_NAME)
    if subscribed and kind not in subscription.kinds.split(","):
        raise LookupError("当前账号未订阅该场次")
    reports = category_report.latest_reports(db, kind, day, categories)
    if not reports:
        raise LookupError("本场日报尚未更新")
    content = category_report.articles_response(db, [row.id for row in reports])
    return {
        "report": {"title": content["title"], "summary": "", "date": content["content_report_date"], "sections": content["sections"]},
        "share": {"share_id": "", "share_url": "", "image_url": None, "title": content["title"], "template": "classic"},
        "content_report_date": content["content_report_date"],
        "cached": content["cached"],
        "source": "subscription" if subscribed else "category_report",
    }


def list_tasks(db: Session, user_id: str, range_: str, page: int, page_size: int) -> dict:
    query = select(FinPushTask).where(FinPushTask.user_id == user_id)
    today = date.today()
    if range_ == "today":
        query = query.where(FinPushTask.report_date == today)
    elif range_ == "yesterday":
        query = query.where(FinPushTask.report_date == today - timedelta(days=1))
    elif range_ == "earlier":
        query = query.where(FinPushTask.report_date <= today - timedelta(days=2))
    rows = db.scalars(query.order_by(FinPushTask.report_date.desc(), FinPushTask.id.desc())).all()
    items = [
        {
            "id": row.id,
            "kind": row.kind,
            "report_date": f"{row.report_date:%Y-%m-%d}",
            "category_report_ids": [int(value) for value in row.category_report_ids.split(",") if value.isdigit()],
            "title": row.title,
            "url": row.url,
            "short_code": row.short_code,
            "status": row.status,
            "attempts": row.attempts,
            "error_msg": row.error_msg,
            "sent_at": row.sent_at.isoformat() if row.sent_at else None,
        }
        for row in rows[(page - 1) * page_size:page * page_size]
    ]
    return {"total": len(rows), "items": items}


def get_task(db: Session, task_id: int, user_id: str) -> dict | None:
    row = db.scalar(select(FinPushTask).where(FinPushTask.id == task_id, FinPushTask.user_id == user_id))
    if row is None:
        return None
    return {
        "id": row.id,
        "kind": row.kind,
        "report_date": f"{row.report_date:%Y-%m-%d}",
        "category_report_ids": [int(value) for value in row.category_report_ids.split(",") if value.isdigit()],
        "title": row.title,
        "url": row.url,
        "short_code": row.short_code,
        "status": row.status,
    }
