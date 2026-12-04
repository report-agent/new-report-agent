"""日报抓取配置表 fin_report_config（键值存储）。

运行时开关和关键词放在表里而不是环境变量：改配置即时生效、无需重启，且可以由
REST 接口管理。DEFAULTS 仅在启动时用于补写缺失配置，运行时只读表内实际值。
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import Column, DateTime, String, func, select, update
from sqlalchemy.orm import Session

from prism_ext.business_db import LONG_TEXT, Base

REPORT_QUERIES: dict[str, list[str]] = {
    "morning": [
        "隔夜美股 欧股 收盘 涨跌",
        "央行 货币政策 早间要闻",
        "宏观经济 政策 今日早间",
        "黄金 原油 大宗商品 隔夜行情",
        "银行 基金 券商 早间 动态",
    ],
    "noon": [
        "A股 上午 盘面 板块 异动",
        "港股 上午 走势 恒生指数",
        "银行 基金 上午 动态 消息",
        "午间 政策 重磅消息",
    ],
    "evening": [
        "A股 收盘 复盘 沪指 成交额",
        "今日 央行 金融政策 汇总",
        "基金 银行 保险 今日要闻",
        "券商 策略 明日展望",
    ],
}

CATEGORY_QUERIES: dict[str, list[str]] = {
    "macro": ["央行 财政部 发改委 最新", "宏观经济 财联社"],
    "bank": ["银行股 收盘", "国有大行 最新", "银行 利率", "银行 业绩 公告"],
    "ins": ["基金 ETF 净值 最新", "公募基金 公告"],
    "sec": ["证券股市 快讯", "A股 收盘"],
}


def _json(values: list[str]) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


DEFAULTS: dict[str, str] = {
    "quality_scoring_enabled": "true",
    "quality_score_batch": "15",
    **{f"report_queries_{kind}": _json(queries) for kind, queries in REPORT_QUERIES.items()},
    **{f"category_queries_{category}": _json(queries) for category, queries in CATEGORY_QUERIES.items()},
}

REMARKS: dict[str, str] = {
    "quality_scoring_enabled": "文章质量评分开关",
    "quality_score_batch": "质量评分每批送评篇数",
    **{f"report_queries_{kind}": f"{kind} 场次主检索关键词（JSON 字符串数组）" for kind in REPORT_QUERIES},
    **{f"category_queries_{category}": f"{category} 分类候选不足时的补抓关键词（JSON 字符串数组）" for category in CATEGORY_QUERIES},
}

_TRUE_VALUES = {"1", "true", "yes", "on"}


class FinReportConfig(Base):
    """日报抓取配置项；key 为主键，value 按 key 语义解析。"""

    __tablename__ = "fin_report_config"

    key = Column(String(64), primary_key=True)
    value = Column(LONG_TEXT, default="", nullable=False)
    remark = Column(String(255), default="", nullable=False, comment="配置中文名称/备注")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, server_default=func.now(), server_onupdate=func.now(), nullable=False)


def seed_defaults(engine) -> None:
    """补写缺失配置及中文备注，已有配置值保持原样。"""
    with engine.begin() as connection:
        existing = dict(connection.execute(select(FinReportConfig.key, FinReportConfig.remark)).all())
        for key, value in DEFAULTS.items():
            remark = REMARKS[key]
            if key not in existing:
                connection.execute(FinReportConfig.__table__.insert().values(key=key, value=value, remark=remark))
            elif existing[key] != remark:
                connection.execute(update(FinReportConfig).where(FinReportConfig.key == key).values(remark=remark))


def get_value(db: Session, key: str) -> str:
    row = db.get(FinReportConfig, key)
    return row.value if row is not None else ""


def get_bool(db: Session, key: str) -> bool:
    return get_value(db, key).strip().lower() in _TRUE_VALUES


def get_int(db: Session, key: str, *, default: int, lo: int, hi: int) -> int:
    try:
        value = int(get_value(db, key).strip())
    except ValueError:
        return default
    return max(lo, min(value, hi))


def _query_list(value: str) -> list[str]:
    try:
        values = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("需要 JSON 字符串数组") from None
    if not isinstance(values, list) or not 1 <= len(values) <= 20:
        raise ValueError("需要包含 1–20 项的 JSON 字符串数组")
    normalized: list[str] = []
    for item in values:
        if not isinstance(item, str):
            raise ValueError("数组每一项都必须是字符串")
        item = item.strip()
        if not 1 <= len(item) <= 512:
            raise ValueError("关键词须为 1–512 个字符")
        if item not in normalized:
            normalized.append(item)
    return normalized


def normalize_value(key: str, value: str) -> str:
    value = value.strip()
    if key.endswith("_enabled"):
        normalized = value.lower()
        if normalized not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            raise ValueError(f"{key} 需要布尔值（true/false）")
        return "true" if normalized in _TRUE_VALUES else "false"
    if key.endswith("_batch"):
        try:
            number = int(value)
        except ValueError:
            raise ValueError(f"{key} 需要整数") from None
        if not 1 <= number <= 30:
            raise ValueError(f"{key} 须在 1-30 之间")
        return str(number)
    if key.startswith(("report_queries_", "category_queries_")):
        try:
            return _json(_query_list(value))
        except ValueError as exc:
            raise ValueError(f"{key}：{exc}") from None
    return value


def get_list(db: Session, key: str) -> list[str]:
    try:
        return _query_list(get_value(db, key))
    except ValueError as exc:
        raise RuntimeError(f"日报关键词配置 {key} 缺失或无效：{exc}") from None


def set_value(db: Session, key: str, value: str) -> None:
    """写入配置项（upsert）；key 合法性由调用方（REST 层）校验。"""
    from prism_ext.database_providers import upsert

    db.execute(
        upsert(
            FinReportConfig.__table__,
            {"key": key, "value": value},
            {"value": value},
            db.get_bind().dialect.name,
        )
    )
    db.commit()


def all_config(db: Session) -> dict[str, str]:
    """返回表内实际配置；默认项由 seed_defaults 持久化。"""
    return {row.key: row.value for row in db.scalars(select(FinReportConfig)).all()}
