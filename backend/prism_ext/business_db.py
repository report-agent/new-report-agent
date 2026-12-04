"""Business storage facade: provider selection, shared models and sessions."""

from __future__ import annotations

import threading

from deerflow_storage import LONG_TEXT as LONG_TEXT
from deerflow_storage import Database
from sqlalchemy import case, inspect, text, update
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import DeclarativeBase, Session

from prism_ext.database_providers import REGISTRY, database_config


class Base(DeclarativeBase):
    pass


_database: Database | None = None
_lock = threading.Lock()


def database_url() -> URL:
    config = database_config()
    return REGISTRY.get(config.backend).url(config.url)


def register_models() -> None:
    # Register the complete product schema before the first database connection.
    from prism_ext import category_report, chat_runs, conversations, credits, daily_report, identity, ingest, report_config, share, subscription, wechat_share  # noqa: F401

    for table in Base.metadata.tables.values():
        table.dialect_options["mysql"].update(engine="InnoDB", charset="utf8mb4", collate="utf8mb4_unicode_ci")


def create_business_engine() -> Engine:
    config = database_config()
    return REGISTRY.get(config.backend).engine(config.url, options=config.options)


def initialize_schema(engine: Engine) -> None:
    register_models()
    inspector = inspect(engine)
    if inspector.has_table("fin_credit_record") and "user_email" in {c["name"] for c in inspector.get_columns("fin_credit_record")}:
        raise RuntimeError("当前数据库仍为邮箱旧结构，请使用已迁移的 fin_daily_agent；不会自动改写旧库")
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    # Add agent metadata to the existing washing-service table without replacing it.
    columns = {c["name"] for c in inspector.get_columns("fin_article")}
    additions = {
        "category": "VARCHAR(32) NOT NULL DEFAULT ''",
        "keyword": "VARCHAR(255) NOT NULL DEFAULT ''",
        "rewritten": "SMALLINT NOT NULL DEFAULT 0",
        "source_type": "VARCHAR(16) NOT NULL DEFAULT 'unknown'",
        "quality_score": "SMALLINT NULL",
        "quality_reason": "VARCHAR(255) NULL",
    }
    for name, definition in additions.items():
        if name not in columns:
            with engine.begin() as connection:
                connection.execute(text(f"ALTER TABLE fin_article ADD COLUMN {name} {definition}"))
            columns.add(name)
    # Existing share-click rows represent share-page opens; article opens use the new nullable relation.
    share_click_columns = {c["name"] for c in inspector.get_columns("fin_share_click")}
    if "article_id" not in share_click_columns:
        definition = "BIGINT UNSIGNED NULL COMMENT '资讯文章 ID，分享首页访问为空'" if engine.dialect.name == "mysql" else "BIGINT NULL"
        with engine.begin() as connection:
            connection.execute(text(f"ALTER TABLE fin_share_click ADD COLUMN article_id {definition}"))
        share_click_columns.add("article_id")
    config_columns = {c["name"] for c in inspector.get_columns("fin_report_config")}
    if "remark" not in config_columns:
        definition = "VARCHAR(255) NOT NULL DEFAULT '' COMMENT '配置中文名称/备注'" if engine.dialect.name == "mysql" else "VARCHAR(255) NOT NULL DEFAULT ''"
        with engine.begin() as connection:
            connection.execute(text(f"ALTER TABLE fin_report_config ADD COLUMN remark {definition}"))
        config_columns.add("remark")
    if engine.dialect.name == "mysql":
        value_column = next(c for c in inspector.get_columns("fin_report_config") if c["name"] == "value")
        if value_column["type"].compile(engine.dialect).upper() != "LONGTEXT":
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE fin_report_config MODIFY COLUMN `value` LONGTEXT NOT NULL"))
    for table in Base.metadata.sorted_tables:
        if table.name == "fin_article":
            actual = columns
        elif table.name == "fin_share_click":
            actual = share_click_columns
        elif table.name == "fin_report_config":
            actual = config_columns
        else:
            actual = {c["name"] for c in inspector.get_columns(table.name)}
        missing = set(table.columns.keys()) - actual
        if missing:
            raise RuntimeError(f"业务表 {table.name} 缺少字段：{', '.join(sorted(missing))}；请先完成表结构迁移")
    for table_name in ("fin_article", "fin_share_click"):
        existing_indexes = {item["name"] for item in inspector.get_indexes(table_name)}
        for index in Base.metadata.tables[table_name].indexes:
            if index.name not in existing_indexes:
                index.create(engine)
    from prism_ext.report_config import seed_defaults

    seed_defaults(engine)


def backfill_categories(engine: Engine) -> int:
    from prism_ext.ingest import _classify_category

    count = 0
    cursor = 0
    while True:
        with engine.begin() as connection:
            rows = connection.execute(text("SELECT id, keyword, title FROM fin_article WHERE category = '' AND id > :cursor ORDER BY id LIMIT 500"), {"cursor": cursor}).fetchall()
            if not rows:
                return count
            table = Base.metadata.tables["fin_article"]
            categories = {row.id: _classify_category(row.keyword or "", row.title or "") for row in rows}
            connection.execute(update(table).where(table.c.id.in_(categories), table.c.category == "").values(category=case(categories, value=table.c.id)))
            cursor = rows[-1].id
            count += len(rows)


def get_session() -> Session:
    global _database
    with _lock:
        if _database is None:
            _database = Database(database_config(), registry=REGISTRY, initialize=initialize_schema)
        database = _database
    return database.session()
