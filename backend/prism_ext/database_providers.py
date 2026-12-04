"""Financial Daily configuration bridge to deerflow_storage."""

from __future__ import annotations

import os
from pathlib import Path

from deerflow_storage import DatabaseConfig, DatabaseProvider, EngineOptions, ProviderRegistry
from sqlalchemy.engine import URL

REGISTRY = ProviderRegistry()


def register_provider(adapter: DatabaseProvider) -> None:
    REGISTRY.register(adapter)


def provider() -> DatabaseProvider:
    try:
        return REGISTRY.get(os.getenv("BUSINESS_DB_BACKEND", "mysql").lower())
    except ValueError:
        raise RuntimeError("未知业务存储后端，请检查 BUSINESS_DB_BACKEND") from None


def database_config() -> DatabaseConfig:
    adapter = provider()
    configured = os.getenv("BUSINESS_DB_URL") or os.getenv("ARTICLE_DB_URL")
    if not configured and adapter.name == "mysql":
        required = ("DB_HOST", "DB_USER", "DB_PASSWORD", "DB_NAME")
        if not all(os.getenv(key) for key in required):
            raise RuntimeError("业务数据必须使用 MySQL：请配置 BUSINESS_DB_URL 或 DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME")
        try:
            port = int(os.getenv("DB_PORT", "3306"))
        except ValueError:
            raise RuntimeError("DB_PORT 必须为整数") from None
        configured = URL.create("mysql+pymysql", username=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"], host=os.environ["DB_HOST"], port=port, database=os.environ["DB_NAME"])
    elif not configured and adapter.name == "sqlite":
        configured = URL.create("sqlite", database=str(Path(__file__).resolve().parent.parent / "data/articles.db"))
    if not configured:
        raise RuntimeError("业务存储适配器需要 BUSINESS_DB_URL")
    try:
        url = adapter.url(configured)
    except ValueError:
        label = "SQLite 适配器" if adapter.name == "sqlite" else "MySQL 适配器" if adapter.name == "mysql" else "业务存储适配器"
        raise RuntimeError(f"{label}连接串格式或数据库类型不匹配；不会回退到其他数据库") from None
    try:
        options = EngineOptions(
            pool_size=int(os.getenv("BUSINESS_DB_POOL_SIZE", "5")),
            max_overflow=int(os.getenv("BUSINESS_DB_MAX_OVERFLOW", "10")),
            pool_timeout=float(os.getenv("BUSINESS_DB_POOL_TIMEOUT", "30")),
            pool_recycle=int(os.getenv("BUSINESS_DB_POOL_RECYCLE", "1800")),
            connect_timeout=int(os.getenv("BUSINESS_DB_CONNECT_TIMEOUT", "10")),
            read_timeout=float(os.getenv("BUSINESS_DB_READ_TIMEOUT", "30")),
            write_timeout=float(os.getenv("BUSINESS_DB_WRITE_TIMEOUT", "30")),
            sqlite_busy_timeout=float(os.getenv("BUSINESS_DB_SQLITE_BUSY_TIMEOUT", "30")),
        )
    except (ValueError, OverflowError):
        raise RuntimeError("业务数据库连接池/超时配置无效，请检查 BUSINESS_DB_* 数值") from None
    return DatabaseConfig(backend=adapter.name, url=url, options=options)


def upsert(table, values: dict, updates: dict, dialect: str):
    """Compatibility entry point; dialect SQL belongs to the reusable provider."""
    return REGISTRY.get(dialect).upsert(table, values, updates)
