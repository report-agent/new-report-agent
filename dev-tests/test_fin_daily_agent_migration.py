"""Migration contracts: no network, real balances, or provider API calls."""

import importlib.util
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

spec = importlib.util.spec_from_file_location(
    "fin_daily_migration",
    Path(__file__).resolve().parents[1] / "backend/scripts/migrate_fin_daily_agent.py",
)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)

USER = "3ec45bd3-42be-41fa-805b-26f9167f5db3"
OTHER = "ff458a55-36c4-4cd4-8527-c672032af629"


@pytest.fixture
def data():
    metadata = MetaData()
    for name in (*migration.BUSINESS_TABLES, *migration.EMPTY_TABLES):
        columns = [Column("id", Integer, primary_key=True)]
        if name in migration.EMAIL_TABLES:
            columns += [Column("user_email", String(128), nullable=False)]
        if name in ("fin_subscription", "fin_push_task"):
            columns += [
                Column("user_id", String(64), nullable=False),
                Column("external_user_id", String(64)),
            ]
        if name == "fin_subscription":
            columns += [Column("gateway_user_id", String(64))]
        if name in ("fin_share", "fin_share_unlock"):
            columns += [Column("owner_user_id", String(64), nullable=False)]
        if name == "fin_share":
            columns += [Column("owner_email", String(128), nullable=False)]
        if name == "fin_ui_conversation":
            columns += [Column("updated_at", DateTime)]
        if name == "fin_share_article":
            columns += [Column("article_id", Integer, ForeignKey("fin_article.id"))]
        if name == "fin_day_category_report_article":
            columns += [Column("article_id", Integer), Column("report_id", Integer)]
        Table(name, metadata, *columns)
    Table(
        "fin_hzy_token",
        metadata,
        Column("user_email", String(128), primary_key=True),
        Column("user_id", String(36)),
        Column("access_enc", String(512)),
    )
    snapshot = {name: [] for name in migration.SOURCE_TABLES}
    snapshot["fin_hzy_identity"] = [
        {
            "user_email": "legacy@example.org",
            "hzy_user_id": "platform-1",
            "user_id": USER,
            "profile_json": '{"nickname":"昵称","phone":"123"}',
        }
    ]
    snapshot["fin_hzy_token"] = [
        {
            "user_email": "legacy@example.org",
            "user_id": USER,
            "access_enc": "encrypted-original",
        }
    ]
    snapshot["fin_credit_record"] = [{"id": 1, "user_email": "legacy@example.org"}]
    snapshot["fin_subscription"] = [
        {
            "id": 1,
            "user_id": "platform-1",
            "external_user_id": "platform-1",
            "gateway_user_id": USER,
        }
    ]
    snapshot["fin_push_task"] = [
        {"id": 2, "user_id": "platform-1", "external_user_id": "platform-1"}
    ]
    snapshot["fin_share"] = [
        {"id": 3, "owner_user_id": USER, "owner_email": "legacy@example.org"}
    ]
    snapshot["fin_article"] = [{"id": 55}]
    snapshot["fin_share_article"] = [{"id": 5, "article_id": 55}]
    snapshot["fin_ui_conversation"] = [
        {"id": 9, "user_email": "unmapped-old-history@example.org"}
    ]
    users = [
        {
            "id": USER,
            "email": "legacy@example.org",
            "oauth_provider": "hzy",
            "oauth_id": "platform-1",
            "system_role": "user",
            "disabled": False,
            "token_version": 6,
            "password_hash": None,
            "created_at": "2026-11-01 01:00:00",
        }
    ]
    return metadata, snapshot, users


def test_schema_removes_email_and_merges_platform_identity(data):
    old, _, _ = data
    schema = migration.build_schema(old)
    assert "fin_hzy_identity" not in schema.tables
    assert "fin_report_generation_budget" not in schema.tables
    assert "users" not in schema.tables
    assert all(
        "email" not in c.name for table in schema.tables.values() for c in table.c
    )
    assert list(schema.tables["fin_hzy_token"].primary_key.columns.keys()) == [
        "user_id"
    ]
    assert "user_email" in old.tables["fin_hzy_token"].c  # source is not mutated
    assert schema.tables["fin_hzy_token"].c.user_id.type.length == 36
    assert "DATETIME(6)" in str(
        CreateTable(schema.tables["fin_user"]).compile(dialect=mysql.dialect())
    )
    for table in schema.sorted_tables:
        str(CreateTable(table).compile(dialect=mysql.dialect()))


def test_owner_mapping_preserves_uuid_tokens_and_excludes_history(data):
    old, snapshot, users = data
    schema = migration.build_schema(old)
    planned = migration.project_rows(snapshot, users, [], schema)
    assert planned["fin_user"][0]["id"] == USER
    assert planned["fin_user"][0]["external_user_id"] == "platform-1"
    assert planned["fin_user"][0]["token_version"] == 6
    assert planned["fin_credit_record"] == [{"id": 1, "user_id": USER}]
    assert planned["fin_hzy_token"] == [
        {"user_id": USER, "access_enc": "encrypted-original"}
    ]
    assert planned["fin_subscription"] == [{"id": 1, "user_id": USER}]
    assert planned["fin_share"] == [{"id": 3, "owner_user_id": USER}]
    assert all(planned[name] == [] for name in migration.EMPTY_TABLES)
    assert snapshot["fin_subscription"][0]["user_id"] == "platform-1"


def test_unknown_billing_owner_is_rejected_before_any_writes(data):
    old, snapshot, users = data
    snapshot["fin_credit_record"][0]["user_email"] = "someone-else@example.org"
    with pytest.raises(migration.MigrationError, match="Unmapped source user"):
        migration.project_rows(snapshot, users, [], migration.build_schema(old))


def test_identity_cannot_silently_attach_to_another_uuid(data):
    _, snapshot, users = data
    snapshot["fin_hzy_identity"][0]["user_id"] = OTHER
    with pytest.raises(migration.MigrationError, match="UUID binding"):
        migration.user_snapshot(users, snapshot["fin_hzy_identity"])


def test_platform_identity_must_match_authenticated_oauth_subject(data):
    _, snapshot, users = data
    users[0]["oauth_id"] = "other-platform-account"
    with pytest.raises(migration.MigrationError, match="OAuth identity"):
        migration.user_snapshot(users, snapshot["fin_hzy_identity"])


def test_subscription_gateway_binding_is_verified(data):
    old, snapshot, users = data
    snapshot["fin_subscription"][0]["gateway_user_id"] = OTHER
    with pytest.raises(migration.MigrationError, match="gateway UUID"):
        migration.project_rows(snapshot, users, [], migration.build_schema(old))


def test_orphaned_article_link_is_rejected(data):
    old, snapshot, users = data
    snapshot["fin_share_article"][0]["article_id"] = 100
    with pytest.raises(migration.MigrationError, match="Broken target relationship"):
        migration.project_rows(snapshot, users, [], migration.build_schema(old))


@pytest.mark.parametrize(
    "table,row",
    [
        ("fin_day_report", {"active": 1}),
        ("fin_day_report", {"status": "generating"}),
        ("fin_chat_submission", {"status": "debit_pending"}),
        ("fin_chat_submission", {"status": "reserved"}),
    ],
)
def test_unresolved_work_must_not_be_abandoned_during_migration(data, table, row):
    _, snapshot, _ = data
    snapshot[table] = [row]
    with pytest.raises(migration.MigrationError):
        migration.ensure_quiescent(snapshot, 0)


def test_local_admin_keeps_password_and_lifecycle_without_email(data):
    _, _, users = data
    users[0].update(
        oauth_provider=None,
        oauth_id=None,
        system_role="admin",
        password_hash="existing-bcrypt-hash",
        disabled=True,
    )
    accounts, _, _ = migration.user_snapshot(users, [])
    assert accounts[0]["username"] == "admin"
    assert accounts[0]["password_hash"] == "existing-bcrypt-hash"
    assert accounts[0]["status"] == "disabled"
    assert "email" not in accounts[0]


def test_platform_account_without_cached_profile_keeps_verified_oauth_subject(data):
    _, _, users = data
    accounts, _, external = migration.user_snapshot(users, [])
    assert accounts[0]["id"] == USER
    assert accounts[0]["external_user_id"] == "platform-1"
    assert accounts[0]["phone"] == ""
    assert external == {"platform-1": USER}


def test_old_share_owner_is_archived_without_claiming_reused_email(data):
    old, snapshot, users = data
    snapshot["fin_share"][0]["owner_user_id"] = OTHER
    planned = migration.project_rows(snapshot, users, [], migration.build_schema(old))
    archived = next(user for user in planned["fin_user"] if user["id"] == OTHER)
    assert archived["status"] == "disabled"
    assert archived["platform"] == "legacy"
    assert archived["external_user_id"] is None
    assert archived["password_hash"] is None
    assert planned["fin_share"][0]["owner_user_id"] == OTHER
    assert (
        next(user for user in planned["fin_user"] if user["id"] == USER)[
            "external_user_id"
        ]
        == "platform-1"
    )


def test_old_local_subscription_preserves_its_original_uuid(data):
    old, snapshot, users = data
    snapshot["fin_subscription"] = [
        {"id": 8, "user_id": OTHER, "gateway_user_id": OTHER, "external_user_id": ""}
    ]
    planned = migration.project_rows(snapshot, users, [], migration.build_schema(old))
    assert planned["fin_subscription"] == [{"id": 8, "user_id": OTHER}]
    assert (
        next(user for user in planned["fin_user"] if user["id"] == OTHER)["status"]
        == "disabled"
    )


def test_pending_template_orders_are_preserved_without_settlement(data):
    old, snapshot, users = data
    old.tables["fin_template_order"].append_column(Column("status", String(16)))
    snapshot["fin_template_order"] = [
        {"id": 7, "user_email": "legacy@example.org", "status": "pending"}
    ]
    migration.ensure_quiescent(snapshot, 0)
    planned = migration.project_rows(snapshot, users, [], migration.build_schema(old))
    assert planned["fin_template_order"] == [
        {"id": 7, "user_id": USER, "status": "pending"}
    ]


def test_real_row_verification_detects_same_count_with_different_values(data):
    old, snapshot, users = data
    schema = migration.build_schema(old)
    planned = migration.project_rows(snapshot, users, [], schema)
    engine = create_engine("sqlite:///:memory:")
    schema.create_all(engine)
    try:
        with engine.begin() as connection:
            for table in schema.sorted_tables:
                rows = planned.get(table.name, [])
                if rows:
                    connection.execute(table.insert(), rows)
            assert (
                migration.verify_target(connection, schema, planned)["fin_user"]["rows"]
                == 1
            )
            connection.execute(
                schema.tables["fin_hzy_token"].update().values(access_enc="different")
            )
            with pytest.raises(migration.MigrationError, match="verification failed"):
                migration.verify_target(connection, schema, planned)
    finally:
        engine.dispose()


def test_fingerprint_ignores_row_order_but_preserves_duplicate_count():
    a = {"id": 1, "created": datetime(2026, 11, 1)}
    b = {"id": 2, "created": datetime(2026, 11, 2)}
    assert migration.fingerprint([a, b]) == migration.fingerprint([b, a])
    assert migration.fingerprint([a, b]) != migration.fingerprint([a, b, b])
