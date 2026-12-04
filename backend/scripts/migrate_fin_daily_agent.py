"""Prepare an email-free MySQL business schema from a read-only server snapshot.

This is a staged database migration, not a runtime database switch. Run inside
the existing backend container so the authoritative framework DB and encrypted
platform credentials never leave the server. Preview is the default.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import sqlite3
import traceback
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    inspect,
    select,
    text,
)
from sqlalchemy.dialects.mysql import DATETIME, LONGTEXT
from sqlalchemy.engine import URL, Engine, make_url

TARGET_DATABASE = "fin_daily_agent"
MIGRATION_KEY = "20261110_email_free_business_v1"
# These are owned by this product, not the unrelated API application's users,
# tags, crawl logs, backup tables, or a second local credit-balance ledger.
BUSINESS_TABLES = (
    "fin_article",
    "fin_credit_record",
    "fin_template_order",
    "fin_day_report",
    "fin_day_category_report",
    "fin_day_category_report_article",
    "fin_report_config",
    "fin_subscription",
    "fin_push_task",
    "fin_share",
    "fin_share_article",
    "fin_wechat_visitor",
    "fin_share_click",
    "fin_share_unlock",
)
EMPTY_TABLES = ("fin_chat_submission", "fin_ui_conversation", "fin_ui_conversation_turn")
EMAIL_TABLES = ("fin_credit_record", "fin_template_order", "fin_chat_submission", "fin_ui_conversation")
SOURCE_TABLES = (*BUSINESS_TABLES, *EMPTY_TABLES, "fin_hzy_identity", "fin_hzy_token")


class MigrationError(RuntimeError):
    """Safe, deliberately non-personal migration diagnostic."""


def canonical(value):
    if isinstance(value, dict):
        return {str(k): canonical(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [canonical(v) for v in value]
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value.isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode("ascii")}
    return value


def fingerprint(rows: list[dict]) -> str:
    # Order-independent, but multiplicity-preserving: every duplicate matters.
    hashes = sorted(hashlib.sha256(json.dumps(canonical(row), sort_keys=True, ensure_ascii=False).encode()).hexdigest() for row in rows)
    return hashlib.sha256("\n".join(hashes).encode()).hexdigest()


def as_datetime(value):
    if value is None or isinstance(value, datetime):
        result = value
    else:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result is not None and result.tzinfo is not None:
        result = result.astimezone(UTC).replace(tzinfo=None)
    return result


def read_framework(path: Path) -> tuple[list[dict], list[dict]]:
    if not path.is_file():
        raise MigrationError("Authoritative framework database does not exist")
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        users = [dict(row) for row in db.execute("SELECT * FROM users")]
        preferences = [dict(row) for row in db.execute("SELECT * FROM user_preferences")]
    return users, preferences


def user_snapshot(framework_users: list[dict], identities: list[dict]) -> tuple[list[dict], dict[str, str], dict[str, str]]:
    by_email: dict[str, dict] = {}
    ids: set[str] = set()
    for row in framework_users:
        uid = str(UUID(str(row["id"])))
        email = str(row["email"]).lower()
        if uid in ids or email in by_email:
            raise MigrationError("Duplicate framework user identity")
        by_email[email] = row
        ids.add(uid)
    by_identity: dict[str, dict] = {}
    external: dict[str, str] = {}
    for row in identities:
        email = str(row["user_email"]).lower()
        account = by_email.get(email)
        if account is None:
            raise MigrationError("Platform identity has no authoritative framework account")
        uid = str(UUID(str(account["id"])))
        ext = str(row["hzy_user_id"])
        if not ext or email in by_identity or ext in external:
            raise MigrationError("Ambiguous platform identity")
        if account.get("oauth_provider") != "hzy" or str(account.get("oauth_id")) != ext:
            raise MigrationError("Platform binding disagrees with framework OAuth identity")
        if row.get("user_id") and str(row["user_id"]) != uid:
            raise MigrationError("Existing platform UUID binding disagrees with framework account")
        by_identity[email] = row
        external[ext] = uid
    users = []
    platform_keys: set[tuple] = set()
    for email, account in by_email.items():
        identity = by_identity.get(email, {})
        try:
            profile = json.loads(identity.get("profile_json") or "{}")
        except (ValueError, TypeError):
            raise MigrationError("Malformed platform profile") from None
        if not isinstance(profile, dict):
            raise MigrationError("Malformed platform profile")
        platform = str(account.get("oauth_provider") or "local")
        ext = str(account["oauth_id"]) if account.get("oauth_id") is not None else None
        if ext is not None:
            key = (platform, ext)
            if key in platform_keys:
                raise MigrationError("Duplicate platform user")
            platform_keys.add(key)
            # Some accounts completed framework provisioning but have no cached
            # business profile. Preserve their authenticated OAuth subject; do
            # not invent a profile/token or derive identity from an email.
            if platform == "hzy":
                previous = external.setdefault(ext, str(UUID(str(account["id"]))))
                if previous != str(UUID(str(account["id"]))):
                    raise MigrationError("Duplicate platform-to-framework binding")
        uid = str(UUID(str(account["id"])))
        role = str(account.get("system_role") or "user")
        identity_status = identity.get("status", "active")
        if identity_status not in ("active", "disabled"):
            raise MigrationError("Unrecognized business user status")
        users.append(
            {
                "id": uid,
                "platform": platform,
                "external_user_id": ext,
                "username": ("admin" if role == "admin" else "local-" + uid) if platform == "local" else None,
                "nickname": str(identity.get("nickname") or profile.get("nickname") or profile.get("nickName") or profile.get("name") or ("管理员" if role == "admin" else "用户"))[:128],
                "avatar": str(identity.get("avatar") or profile.get("avatar") or "")[:1024],
                "phone": str(identity.get("phone") or profile.get("phone") or profile.get("mobile") or "")[:32],
                "system_role": role,
                "status": "disabled" if account.get("disabled") or identity_status == "disabled" else "active",
                "password_hash": account.get("password_hash"),
                "needs_setup": int(bool(account.get("needs_setup"))),
                "token_version": int(account.get("token_version") or 0),
                "created_at": as_datetime(account["created_at"]),
                "last_login_at": as_datetime(identity.get("last_login_at")),
            }
        )
    return users, {email: str(UUID(str(row["id"]))) for email, row in by_email.items()}, external


def build_schema(legacy: MetaData) -> MetaData:
    """Copy reviewed business tables, preserving MySQL types and relationships."""
    metadata = MetaData()
    Table(
        "fin_user",
        metadata,
        Column("id", String(36), primary_key=True, comment="本站稳定 UUID，框架执行及业务关联标识"),
        Column("platform", String(32), nullable=False, comment="认证来源：hzy/local 等"),
        Column("external_user_id", String(64), nullable=True, comment="平台认证返回的用户 ID"),
        Column("username", String(64), nullable=True, unique=True, comment="仅本地管理账户使用的登录名"),
        Column("nickname", String(128), nullable=False),
        Column("avatar", String(1024), nullable=False),
        Column("phone", String(32), nullable=False, comment="可变资料，不作为用户主键"),
        Column("system_role", String(32), nullable=False),
        Column("status", String(16), nullable=False),
        Column("password_hash", String(255), nullable=True),
        Column("needs_setup", SmallInteger, nullable=False),
        Column("token_version", Integer, nullable=False),
        Column("created_at", DateTime().with_variant(DATETIME(fsp=6), "mysql"), nullable=False),
        Column("last_login_at", DateTime().with_variant(DATETIME(fsp=6), "mysql"), nullable=True),
        UniqueConstraint("platform", "external_user_id", name="uq_fin_user_platform_subject"),
        comment="平台身份权威下的本站用户账户；不保存邮箱，不保存平台积分余额",
    )
    Table(
        "fin_user_preference",
        metadata,
        Column("user_id", String(36), ForeignKey("fin_user.id"), primary_key=True),
        Column("key", String(40), primary_key=True),
        Column("value", JSON, nullable=True),
        comment="本站用户配置，按用户与配置键独立保存",
    )
    for name in (*BUSINESS_TABLES, *EMPTY_TABLES, "fin_hzy_token"):
        if name not in legacy.tables:
            raise MigrationError(f"Required source schema missing: {name}")
        old = legacy.tables[name]
        removed = set()
        if name in EMAIL_TABLES or name == "fin_hzy_token":
            removed.add("user_email")
        if name == "fin_share":
            removed.add("owner_email")
        if name == "fin_subscription":
            removed.update(("gateway_user_id", "external_user_id"))
        if name == "fin_push_task":
            removed.add("external_user_id")
        columns = []
        for column in old.c:
            if column.name in removed:
                continue
            # Source reflection stays untouched. Only these standalone copies
            # are normalized; source DDL/ORM metadata is never mutated.
            cloned = column._copy()
            cloned.foreign_keys.clear()
            if column.name == "user_id" and name in ("fin_subscription", "fin_push_task", "fin_hzy_token"):
                cloned.type = String(36)
                cloned.nullable = False
                if name == "fin_hzy_token":
                    cloned.primary_key = True
            columns.append(cloned)
        table = Table(name, metadata, *columns, comment=old.comment)
        for constraint in old.constraints:
            if isinstance(constraint, UniqueConstraint) and not removed.intersection(c.name for c in constraint.columns):
                table.append_constraint(UniqueConstraint(*(c.name for c in constraint.columns), name=constraint.name))
        for index in old.indexes:
            keys = [c.name for c in index.columns]
            if not removed.intersection(keys):
                Index(index.name, *(table.c[k] for k in keys), unique=index.unique)
        if name in EMAIL_TABLES or name == "fin_hzy_token":
            if "user_id" not in table.c:
                table.append_column(Column("user_id", String(36), nullable=False, primary_key=name == "fin_hzy_token"))
            table.c.user_id.append_foreign_key(ForeignKey("fin_user.id"))
            if name != "fin_hzy_token":
                Index(f"ix_{name}_user_id", table.c.user_id)
        if name in ("fin_subscription", "fin_push_task"):
            table.c.user_id.append_foreign_key(ForeignKey("fin_user.id"))
        if name in ("fin_share", "fin_share_unlock"):
            table.c.owner_user_id.append_foreign_key(ForeignKey("fin_user.id"))
        if name == "fin_ui_conversation":
            Index("ix_ui_conversation_owner_updated", table.c.user_id, table.c.updated_at)
        # Restore the existing intra-business FK contracts after copying columns.
        for constraint in old.foreign_key_constraints:
            for element in constraint.elements:
                if element.parent.name not in removed:
                    table.c[element.parent.name].append_foreign_key(ForeignKey(element.target_fullname, ondelete=constraint.ondelete))
    for table in metadata.tables.values():
        table.dialect_options["mysql"].update(engine="InnoDB", charset="utf8mb4", collate="utf8mb4_unicode_ci")
        if any("email" in col.name.lower() for col in table.c):
            raise MigrationError("Unreviewed email column in target schema")
    Table(
        "fin_schema_migration",
        metadata,
        Column("id", String(64), primary_key=True),
        Column("source_database", String(64), nullable=False),
        Column("snapshot_digest", String(64), nullable=False),
        Column("result_json", Text().with_variant(LONGTEXT(), "mysql"), nullable=False),
        Column("created_at", DateTime, nullable=False),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
        comment="新库初始化回执，防止重复导入或覆盖现有数据",
    )
    return metadata


def project_rows(snapshot: dict[str, list[dict]], framework_users: list[dict], preferences: list[dict], metadata: MetaData) -> dict[str, list[dict]]:
    users, emails, external = user_snapshot(framework_users, snapshot["fin_hzy_identity"])
    valid_users = {r["id"] for r in users}
    archived = set()
    candidates = []
    for name in ("fin_share", "fin_share_unlock"):
        candidates.extend((row.get("owner_user_id"), row.get("created_at")) for row in snapshot[name])
    for name in ("fin_subscription", "fin_push_task"):
        for row in snapshot[name]:
            if not row.get("external_user_id"):
                candidate = row.get("gateway_user_id") or row.get("user_id")
                candidates.append((candidate, row.get("created_at")))
    for candidate, created in candidates:
        if candidate in valid_users or candidate in external:
            continue
        try:
            uid = str(UUID(str(candidate)))
        except ValueError:
            raise MigrationError("Historical business owner has neither a verified identity nor a UUID") from None
        # Do not attach orphaned records to a replacement account just because
        # a legacy email was reused. Retain the original UUID without granting
        # credentials, a platform identity, or active-account status.
        users.append(
            {
                "id": uid,
                "platform": "legacy",
                "external_user_id": None,
                "username": None,
                "nickname": "历史归档用户",
                "avatar": "",
                "phone": "",
                "system_role": "user",
                "status": "disabled",
                "password_hash": None,
                "needs_setup": 0,
                "token_version": 0,
                "created_at": as_datetime(created) or datetime(1970, 1, 1),
                "last_login_at": None,
            }
        )
        valid_users.add(uid)
        archived.add(uid)
    planned: dict[str, list[dict]] = {"fin_user": users, "fin_user_preference": []}
    for preference in preferences:
        if preference["user_id"] not in valid_users:
            raise MigrationError("User preference references an unknown account")
        value = preference["value"]
        if isinstance(value, str):
            value = json.loads(value)
        planned["fin_user_preference"].append({"user_id": preference["user_id"], "key": preference["key"], "value": value})
    for name in (*BUSINESS_TABLES, *EMPTY_TABLES, "fin_hzy_token"):
        planned[name] = []
        for source in [] if name in EMPTY_TABLES else snapshot[name]:
            row = {k: v for k, v in source.items() if k in metadata.tables[name].c}
            if name in EMAIL_TABLES or name == "fin_hzy_token":
                uid = emails.get(str(source.get("user_email") or "").lower())
                if uid is None:
                    raise MigrationError(f"Unmapped source user in {name}")
                if source.get("user_id") and str(source["user_id"]) != uid:
                    raise MigrationError(f"Conflicting source UUID in {name}")
                row["user_id"] = uid
            if name in ("fin_subscription", "fin_push_task"):
                ext = str(source.get("external_user_id") or "")
                candidate = str(source.get("gateway_user_id") or source.get("user_id") or "")
                if ext:
                    uid = external.get(ext)
                    if uid is None:
                        raise MigrationError(f"Unmapped platform subscription in {name}")
                    if candidate in valid_users and candidate != uid:
                        raise MigrationError(f"Conflicting subscription owner in {name}")
                    # Existing user_id is the external business ID in this schema.
                    if name == "fin_subscription" and source.get("gateway_user_id") and source["gateway_user_id"] != uid:
                        raise MigrationError("Conflicting subscription gateway UUID")
                else:
                    uid = candidate if candidate in valid_users else external.get(candidate)
                if uid is None:
                    raise MigrationError(f"Unmapped subscription owner in {name}")
                row["user_id"] = uid
            if name in ("fin_share", "fin_share_unlock"):
                if row.get("owner_user_id") not in valid_users:
                    raise MigrationError(f"Unknown share owner in {name}")
                if name == "fin_share" and source.get("owner_email"):
                    if row["owner_user_id"] not in archived and emails.get(str(source["owner_email"]).lower()) != row["owner_user_id"]:
                        raise MigrationError("Share owner UUID disagrees with legacy owner")
            planned[name].append(row)
    validate_relations(planned, metadata)
    return planned


def validate_relations(planned: dict[str, list[dict]], metadata: MetaData) -> None:
    for name, rows in planned.items():
        table = metadata.tables[name]
        primary = [c.name for c in table.primary_key]
        keys = [tuple(r[k] for k in primary) for r in rows]
        if len(set(keys)) != len(keys):
            raise MigrationError(f"Duplicate target primary key in {name}")
        unique_sets = [[c.name for c in cst.columns] for cst in table.constraints if isinstance(cst, UniqueConstraint)]
        unique_sets.extend([c.name for c in idx.columns] for idx in table.indexes if idx.unique)
        for columns in unique_sets:
            values = [tuple(r.get(k) for k in columns) for r in rows]
            values = [value for value in values if all(v is not None for v in value)]
            if len(values) != len(set(values)):
                raise MigrationError(f"Duplicate target unique key in {name}")
        for constraint in table.foreign_key_constraints:
            elements = list(constraint.elements)
            target = elements[0].column.table.name
            targets = {tuple(row[e.column.name] for e in elements) for row in planned[target]}
            for row in rows:
                key = tuple(row[e.parent.name] for e in elements)
                if all(v is not None for v in key) and key not in targets:
                    raise MigrationError(f"Broken target relationship: {name} -> {target}")
    # These older business relationships were not declared as SQL FKs.
    extra_relations = (
        ("fin_day_category_report_article", "report_id", "fin_day_category_report", "id"),
        ("fin_day_category_report_article", "article_id", "fin_article", "id"),
    )
    for source, key, target, target_key in extra_relations:
        valid = {row[target_key] for row in planned[target]}
        if any(row[key] not in valid for row in planned[source]):
            raise MigrationError(f"Broken category report relationship: {source}")
    category_ids = {str(row["id"]) for row in planned["fin_day_category_report"]}
    for row in planned["fin_push_task"]:
        if any(value not in category_ids for value in str(row.get("category_report_ids") or "").split(",") if value):
            raise MigrationError("Push task references an unknown category report")


def ensure_quiescent(source_snapshot: dict, active_runs: int) -> None:
    if active_runs:
        raise MigrationError("Framework has active runs; migration has not started")
    if any(row.get("active") or row.get("status") == "generating" for row in source_snapshot["fin_day_report"]):
        raise MigrationError("A report is generating; reconcile before migration")
    if any(row.get("status") in ("reserved", "debit_pending") for row in source_snapshot["fin_chat_submission"]):
        raise MigrationError("Unresolved chat admission/debit receipt; reconcile before excluding old runs")


def backup_snapshot(directory: Path, source_snapshot: dict, users: list, preferences: list) -> Path:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.stat().st_mode & 0o077:
        raise MigrationError("Backup directory must be restricted to its owner")
    path = directory / (datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + "-source.json.gz")
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb") as compressed:
            payload = {"framework_users": users, "user_preferences": preferences, "business": source_snapshot}
            compressed.write(json.dumps(canonical(payload), ensure_ascii=False).encode())
    return path


def verify_target(connection, metadata: MetaData, planned: dict) -> dict:
    results = {}
    for table in metadata.sorted_tables:
        if table.name == "fin_schema_migration":
            continue
        actual = [dict(row) for row in connection.execute(select(table)).mappings()]
        expected = planned[table.name]
        if len(actual) != len(expected) or fingerprint(actual) != fingerprint(expected):
            primary = [column.name for column in table.primary_key]
            indexed = {tuple(row[key] for key in primary): row for row in expected}
            changed = set()
            for row in actual:
                previous = indexed.get(tuple(row[key] for key in primary), {})
                changed.update(key for key in row if canonical(row[key]) != canonical(previous.get(key)))
            raise MigrationError(f"Target data verification failed: {table.name}; changed columns: {','.join(sorted(changed))}")
        results[table.name] = {"rows": len(actual), "sha256": fingerprint(actual)}
    return results


def migrate(source: Engine, target: Engine, framework_db: Path, *, apply: bool = False, backup_dir: Path | None = None) -> dict:
    if source.dialect.name != "mysql" or target.dialect.name != "mysql":
        raise MigrationError("Both business endpoints must explicitly use MySQL")
    if target.url.database != TARGET_DATABASE or source.url.database == target.url.database:
        raise MigrationError("Only the distinct fin_daily_agent target is allowed")
    # Successful repeated applications verify the original receipt, never replay
    # a newer changing source snapshot onto a database that already has data.
    target_exists = False
    with source.connect() as connection:
        target_exists = bool(connection.scalar(text("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=:name"), {"name": TARGET_DATABASE}))
    if target_exists and "fin_schema_migration" in inspect(target).get_table_names():
        with target.connect() as connection:
            receipt = connection.execute(text("SELECT result_json FROM fin_schema_migration WHERE id=:id"), {"id": MIGRATION_KEY}).scalar()
            if receipt:
                recorded = json.loads(receipt)
                for name, expected in recorded["verification"].items():
                    table = Table(name, MetaData(), autoload_with=connection)
                    rows = [dict(row) for row in connection.execute(select(table)).mappings()]
                    if len(rows) != expected["rows"] or fingerprint(rows) != expected["sha256"]:
                        raise MigrationError("Applied target has changed; no automatic re-import is allowed")
                return {"status": "already_applied", "target": TARGET_DATABASE, "tables": {n: v["rows"] for n, v in recorded["verification"].items()}}
    users, preferences = read_framework(framework_db)
    with sqlite3.connect(framework_db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        active = db.execute("SELECT COUNT(*) FROM runs WHERE status IN ('pending','running')").fetchone()[0]
    legacy = MetaData()
    snapshot = {}
    with source.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        connection.execute(text("START TRANSACTION WITH CONSISTENT SNAPSHOT"))
        for name in SOURCE_TABLES:
            table = Table(name, legacy, autoload_with=connection, resolve_fks=False)
            snapshot[name] = [dict(row) for row in connection.execute(select(table)).mappings()]
        connection.rollback()
    ensure_quiescent(snapshot, active)
    metadata = build_schema(legacy)
    planned = project_rows(snapshot, users, preferences, metadata)
    result = {
        "status": "preview",
        "source_database": source.url.database,
        "target": TARGET_DATABASE,
        "tables": {name: len(rows) for name, rows in planned.items()},
        "empty_history_tables": list(EMPTY_TABLES),
        "pending_template_orders_preserved": sum(row.get("status") == "pending" for row in snapshot["fin_template_order"]),
        "disabled_archived_owners_preserved": sum(row["platform"] == "legacy" for row in planned["fin_user"]),
        "excluded_tables": [
            "users (unrelated API)",
            "fin_credit_account",
            "fin_hzy_identity (merged into fin_user)",
            "fin_report_subscription",
            "fin_report_generation_budget",
            "API tags/crawl tables",
            "backup tables",
            "framework threads/runs/checkpoints",
        ],
    }
    if not apply:
        return result
    if backup_dir is None:
        raise MigrationError("Apply requires a private server-side backup directory")
    backup = backup_snapshot(backup_dir, snapshot, users, preferences)
    if not target_exists:
        with source.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text("CREATE DATABASE `fin_daily_agent` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"))
    existing = inspect(target).get_table_names()
    unknown = set(existing) - set(metadata.tables)
    if unknown:
        raise MigrationError("Target contains unrecognized tables; no DDL or data overwrite is allowed")
    with target.connect() as connection:
        for name in existing:
            if connection.scalar(text(f"SELECT COUNT(*) FROM `{name}`")):
                raise MigrationError("Target is not empty; existing data will not be overwritten")
    metadata.create_all(target)
    # Resume an interrupted empty-schema preparation from this script's earlier
    # default DATETIME DDL. Framework timestamps carry microseconds; rounding
    # those silently would make the copy differ from its authoritative source.
    actual_user_columns = {column["name"]: column for column in inspect(target).get_columns("fin_user")}
    for name, nullable in (("created_at", False), ("last_login_at", True)):
        if getattr(actual_user_columns[name]["type"], "fsp", None) != 6:
            with target.begin() as connection:
                connection.execute(text(f"ALTER TABLE fin_user MODIFY COLUMN `{name}` DATETIME(6) {'NULL' if nullable else 'NOT NULL'}"))
    with target.begin() as connection:
        for table in metadata.sorted_tables:
            if table.name == "fin_schema_migration":
                continue
            rows = planned[table.name]
            for offset in range(0, len(rows), 100):
                connection.execute(table.insert(), rows[offset : offset + 100])
        verification = verify_target(connection, metadata, planned)
        result.update(status="applied", verification=verification, backup_path=str(backup))
        connection.execute(
            metadata.tables["fin_schema_migration"]
            .insert()
            .values(
                id=MIGRATION_KEY,
                source_database=source.url.database,
                snapshot_digest=hashlib.sha256(json.dumps({n: fingerprint(rows) for n, rows in planned.items()}, sort_keys=True).encode()).hexdigest(),
                result_json=json.dumps(result, ensure_ascii=False),
                created_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
    # Verify committed rows through a fresh transaction before reporting success.
    with target.connect() as connection:
        verify_target(connection, metadata, planned)
    return result


def configured_url() -> URL:
    configured = os.getenv("BUSINESS_DB_URL") or os.getenv("ARTICLE_DB_URL")
    if configured:
        return make_url(configured)
    return URL.create("mysql+pymysql", username=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"], host=os.environ["DB_HOST"], port=int(os.getenv("DB_PORT", "3306")), database=os.environ["DB_NAME"], query={"charset": "utf8mb4"})


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--framework-db", type=Path, required=True)
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    source = target = None
    try:
        url = configured_url()
        source = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 10, "read_timeout": 120, "write_timeout": 120})
        target = create_engine(url.set(database=TARGET_DATABASE), pool_pre_ping=True, connect_args={"connect_timeout": 10, "read_timeout": 120, "write_timeout": 120})
        result = migrate(source, target, args.framework_db, apply=args.apply, backup_dir=args.backup_dir)
        print(json.dumps(result, ensure_ascii=False))
    except MigrationError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}))
        raise SystemExit(1) from None
    except Exception as exc:
        # Driver exceptions can include row values, SQL parameters and tokens.
        original = getattr(exc, "orig", None)
        code = original.args[0] if original and original.args and isinstance(original.args[0], int) else None
        frames = [frame.lineno for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == __file__]
        statement = str(getattr(exc, "statement", "") or "").strip()
        ddl_diagnostic = str(original.args[1]) if original and len(original.args) > 1 and statement.upper().startswith("CREATE TABLE") else None
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "database_error_code": code,
                    "ddl_diagnostic": ddl_diagnostic,
                    "script_lines": frames,
                    "reason": "No source changes; target data writes are transactional. Inspect securely on server.",
                }
            )
        )
        raise SystemExit(1) from None
    finally:
        if source is not None:
            source.dispose()
        if target is not None:
            target.dispose()


if __name__ == "__main__":
    main()
