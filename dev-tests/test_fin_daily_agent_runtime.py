"""Email-free account and ownership contracts; isolated DB, mocked platform calls."""

import asyncio
import re
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.orm import sessionmaker

from app.gateway.auth.local_provider import LocalAuthProvider
from app.gateway.auth.models import User
from app.gateway.auth.repositories.base import (
    LastActiveAdminError,
    LastAdminRemainsError,
)
from deerflow.runtime.user_context import reset_current_user, set_current_user
from prism_ext import (
    business_db,
    chat_runs,
    conversations,
    credits,
    identity,
    subscription,
)
from prism_ext.user_repository import MySQLUserRepository


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def database(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'isolated.db'}", connect_args={"timeout": 15}
    )

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    business_db.register_models()
    business_db.initialize_schema(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    for module, name in (
        (identity, "get_session"),
        (subscription, "get_session"),
        (chat_runs, "get_session"),
        (conversations, "_get_session"),
        (credits, "_get_session"),
    ):
        monkeypatch.setattr(module, name, factory, raising=False)
    monkeypatch.setattr(business_db, "get_session", factory)
    monkeypatch.setattr(credits, "_hc_available", lambda *a: True)
    monkeypatch.setattr(credits, "get_remaining_points", lambda *a: 100)
    monkeypatch.setattr(
        credits, "deduct_via_hc", lambda **kw: {"remainingPoints": "99"}
    )
    yield factory, MySQLUserRepository(factory), engine
    engine.dispose()


def new_user(repo, **fields):
    return run(repo.create_user(User(username=f"user-{uuid4().hex[:8]}", **fields)))


def test_schema_matches_prepared_mysql_columns(database):
    ddl = (
        Path(__file__).resolve().parents[1] / "deploy/sql/fin_daily_agent.sql"
    ).read_text(encoding="utf-8")
    expected = {}
    for name, body in re.findall(
        r"CREATE TABLE IF NOT EXISTS `([^`]+)` \((.*?)\n\) ENGINE", ddl, re.S
    ):
        expected[name] = set(re.findall(r"^  `([^`]+)`", body, re.M))
    assert expected
    for table in business_db.Base.metadata.tables.values():
        assert set(table.columns.keys()) <= expected[table.name], table.name
        assert not any("email" in c for c in table.columns.keys())
    assert "fin_hzy_identity" not in business_db.Base.metadata.tables
    assert "fin_report_subscription" not in business_db.Base.metadata.tables
    assert "fin_report_generation_budget" not in expected
    assert expected["fin_day_report"] == set(business_db.Base.metadata.tables["fin_day_report"].columns.keys())
    assert "users" not in inspect(database[2]).get_table_names()


def test_username_password_login_without_email(database):
    repo = database[1]
    provider = LocalAuthProvider(repo)
    admin = run(provider.create_first_admin("admin", "A-strong-password-982"))
    assert admin.email is None and admin.username == "admin"
    user = run(
        provider.authenticate(
            {"username": " ADMIN ", "password": "A-strong-password-982"}
        )
    )
    assert user.id == admin.id
    assert (
        run(
            provider.authenticate(
                {"username": "admin@local.dev", "password": "A-strong-password-982"}
            )
        )
        is None
    )
    assert run(repo.get_user_by_email("admin")) is None
    assert run(provider.create_first_admin("second", "A-strong-password-982")) is None


def test_last_admin_and_stale_credential_write(database):
    repo = database[1]
    first = new_user(repo, system_role="admin")
    with pytest.raises(LastAdminRemainsError):
        run(repo.update_system_role(str(first.id), "user"))
    with pytest.raises(LastActiveAdminError):
        run(repo.set_disabled(str(first.id), True))
    new_user(repo, system_role="admin")
    run(repo.update_system_role(str(first.id), "user"))
    run(repo.set_disabled(str(first.id), True))
    first.password_hash = "replacement"
    first.token_version += 1
    updated = run(repo.update_user(first))
    assert updated.disabled and updated.system_role == "user"
    assert updated.token_version == 1


def test_platform_subject_unique_and_local_namespace_separate(database):
    repo = database[1]
    user = run(repo.create_user(User(oauth_provider="hzy", oauth_id="platform-1")))
    assert user.email is None and user.username is None
    assert run(repo.get_user_by_oauth("hzy", "platform-1")).id == user.id
    with pytest.raises(ValueError):
        run(repo.create_user(User(oauth_provider="hzy", oauth_id="platform-1")))
    local = run(repo.create_user(User(username="platform-1")))
    assert local.id != user.id


def test_disabled_platform_cannot_login_or_bind_other_subject(database, monkeypatch):
    from prism_ext import hzy

    monkeypatch.setattr(hzy, "_get_session", database[0])
    repo = database[1]
    provider = LocalAuthProvider(repo)
    user = run(hzy._provision_hzy_user(provider, {"id": "platform-1"}))
    hzy.upsert_identity(
        str(user.id), {"id": "platform-1", "nickname": "昵称", "phone": "13800000000"}
    )
    assert hzy.get_identity(str(user.id))["nickname"] == "昵称"
    with pytest.raises(HTTPException):
        hzy.upsert_identity(str(user.id), {"id": "other"})
    run(repo.set_disabled(str(user.id), True))
    with pytest.raises(HTTPException) as error:
        run(hzy._provision_hzy_user(provider, {"id": "platform-1"}))
    assert error.value.status_code == 403


def test_encrypted_tokens_follow_uuid(database, monkeypatch):
    from cryptography.fernet import Fernet
    from prism_ext import hzy

    monkeypatch.setattr(hzy, "_get_session", database[0])
    monkeypatch.setattr(hzy, "_FERNET_CACHE", (Fernet(Fernet.generate_key()),))
    user = run(database[1].create_user(User(oauth_provider="hzy", oauth_id="p1")))
    hzy.save_tokens(
        str(user.id),
        {"accessToken": "private-token", "refreshToken": "private-refresh"},
    )
    with database[0]() as db:
        row = db.get(identity.HzyToken, str(user.id))
        assert "private-token" not in row.access_enc
    assert hzy.get_valid_access_token(str(user.id)) == "private-token"
    assert hzy.get_valid_access_token(str(uuid4())) is None


def test_preferences_use_product_account(database):
    repo = database[1]
    user, other = new_user(repo), new_user(repo)
    run(repo.patch_preferences(str(user.id), {"locale": "zh-CN", "mode": "flash"}))
    run(repo.patch_preferences(str(user.id), {"mode": "thinking"}))
    assert run(repo.get_preferences(str(user.id))) == {
        "locale": "zh-CN",
        "mode": "thinking",
    }
    assert run(repo.get_preferences(str(other.id))) == {}


def test_subscription_external_hints_cannot_cross_owners(database):
    repo = database[1]
    user, other = new_user(repo), new_user(repo)
    with database[0]() as db:
        subscription.save_subscription(
            db, str(user.id), "p1", str(user.id), ["macro"], ["morning"]
        )
        assert (
            subscription.get_subscription(
                db, str(other.id), external_user_id="p1", gateway_user_id=str(user.id)
            )
            is None
        )
        assert (
            subscription.cancel_subscription(
                db, str(other.id), gateway_user_id=str(user.id)
            )
            is None
        )
        assert subscription.get_subscription(db, str(user.id)).enabled == 1


def test_credit_and_conversation_ownership(database):
    user, other = new_user(database[1]), new_user(database[1])
    token = set_current_user(user)
    try:
        assert credits.deduct("chat_turn", "request-1")["balance"] == 99
        conversations.save_turn(
            "conversation",
            "thread",
            {"id": "turn1", "question": "Hello", "answer": "Hi"},
        )
        assert len(conversations.list_conversations()) == 1
    finally:
        reset_current_user(token)
    token = set_current_user(other)
    try:
        assert conversations.list_conversations() == []
        with pytest.raises(LookupError):
            conversations.save_turn("conversation", "thread", {"id": "turn2"})
    finally:
        reset_current_user(token)
    with database[0]() as db:
        record = db.scalar(select(credits.CreditRecord))
        assert record.user_id == str(user.id)


def test_no_anonymous_business_fallback():
    with pytest.raises(PermissionError):
        credits._current_user()


def test_chat_receipt_uuid_and_debit_idempotency(database, monkeypatch):
    user = new_user(database[1])
    calls = []
    monkeypatch.setattr(credits, 'deduct_via_hc', lambda **kw: calls.append(kw) or {'remainingPoints': '99'})
    token = set_current_user(user)
    try:
        chat_runs.reserve('request', 'fingerprint', 1)
        chat_runs.reserve('request', 'fingerprint', 1)
        assert calls == []
        chat_runs.admitted('request', 'run')
        chat_runs.admitted('request', 'run')
        assert len(calls) == 1 and calls[0]['user'] == str(user.id)
        assert chat_runs.settle_debit('request', 'run', str(user.id))
        assert len(calls) == 1
        chat_runs.reserve('rejected', 'fingerprint', 1)
        chat_runs.reject('rejected')
        assert len(calls) == 1
    finally:
        reset_current_user(token)


def test_balance_lookup_after_debit_uses_uuid(database, monkeypatch):
    user = new_user(database[1])
    observed = []
    monkeypatch.setattr(credits, 'deduct_via_hc', lambda **kw: {})
    monkeypatch.setattr(credits, 'get_remaining_points', lambda uid: observed.append(uid) or 97)
    token = set_current_user(user)
    try:
        assert credits.deduct('chat_turn', 'lookup-request')['balance'] == 97
        credits.reserve_template('lookup-order', {'template': 'dark'})
        credits.complete_template('lookup-order', {'share_id': 'result'})
    finally:
        reset_current_user(token)
    assert observed and set(observed) == {str(user.id)}
    with database[0]() as db:
        assert [row.balance_after for row in db.scalars(select(credits.CreditRecord))] == [97, 97]


def test_push_resolves_platform_subject_from_user_table(database, monkeypatch):
    from datetime import date
    from app.gateway import hc_agent_client

    user = run(database[1].create_user(User(oauth_provider='hzy', oauth_id='platform-user')))
    calls = []
    monkeypatch.setenv('PUSH_PROVIDER', 'hc')
    monkeypatch.setattr(hc_agent_client, 'call_open_api', lambda path, payload: calls.append(payload))
    with database[0]() as db:
        task = subscription.FinPushTask(user_id=str(user.id), kind='morning', report_date=date.today(), short_code='unique-code')
        db.add(task)
        db.commit()
        assert subscription._send(db, [task]) == {'sent': 1, 'failed': 0}
        assert calls[0]['userId'] == 'platform-user'


def test_share_ownership_has_no_email_dependency(database, monkeypatch):
    from prism_ext import share, wechat_share

    user, other = new_user(database[1]), new_user(database[1])
    monkeypatch.setattr(wechat_share, '_get_session', database[0])
    with database[0]() as db:
        db.add(share.FinShare(share_id='abc123', owner_user_id=str(user.id), title='标题', share_url='https://example.test/share/abc123'))
        db.commit()
    assert len(wechat_share.list_shares(str(user.id))) == 1
    assert wechat_share.list_shares(str(other.id)) == []
    with pytest.raises(LookupError):
        wechat_share.share_stats('abc123', str(other.id))


def test_repository_factory_fails_closed(monkeypatch):
    from app.gateway.auth.repositories.factory import create_user_repository

    monkeypatch.setenv("GATEWAY_USER_REPOSITORY", "missing_product_module:factory")
    with pytest.raises(ModuleNotFoundError):
        create_user_repository(None)
    monkeypatch.setenv("GATEWAY_USER_REPOSITORY", "invalid")
    with pytest.raises(RuntimeError):
        create_user_repository(None)


def test_share_route_owner_uuid_contract(database, monkeypatch):
    from types import SimpleNamespace
    from starlette.requests import Request
    from prism_ext import server

    user = new_user(database[1])
    request = Request({'type': 'http', 'headers': [], 'state': {'user': user}})
    observed = []
    monkeypatch.setattr(server.wechat_share_mod, 'list_shares', lambda owner, limit: observed.append(owner) or [])
    monkeypatch.setattr(server.wechat_share_mod, 'share_stats', lambda share, owner: observed.append(owner) or {})
    monkeypatch.setattr(server.wechat_share_mod, 'visitor_article_stats', lambda share, owner, visitor: observed.append(owner) or {})
    monkeypatch.setattr(server.wechat_share_mod, 'unlock_share', lambda owner, share, mode: observed.append(owner) or {'ok': True})
    server.share_list(request, limit=20)
    server.share_detail_stats('share', request)
    server.share_visitor_article_stats('share', 1, request)
    server.share_unlock('share', SimpleNamespace(mode='single'), request)
    assert observed == [str(user.id)] * 4


def test_old_database_rejected_without_mutation(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE fin_credit_record (user_email TEXT)")
    with pytest.raises(RuntimeError, match="旧结构"):
        business_db.initialize_schema(engine)
    assert inspect(engine).get_table_names() == ["fin_credit_record"]
    engine.dispose()


def test_platform_exchange_to_session_and_revocation(database, monkeypatch):
    """Exercise the real HTTP exchange + JWT lookup against the product repository."""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from cryptography.fernet import Fernet
    from app.gateway import deps
    from app.gateway.auth import config as auth_config
    from app.gateway.routers import auth
    from prism_ext import hzy

    repo = database[1]
    provider = LocalAuthProvider(repo)
    monkeypatch.setattr(
        auth_config,
        "_auth_config",
        auth_config.AuthConfig(jwt_secret="isolated-test-key-" * 4),
    )
    monkeypatch.setattr(hzy, "_FERNET_CACHE", (Fernet(Fernet.generate_key()),))
    monkeypatch.setattr(hzy, "_get_session", database[0])
    monkeypatch.setattr(hzy, "LOGIN_ENABLED", True)
    monkeypatch.setattr(hzy, "MOCK", True)
    monkeypatch.setattr(hzy, "get_local_provider", lambda: provider)
    monkeypatch.setattr(deps, "get_local_provider", lambda: provider)

    async def permissions(*a):
        return ["threads:read"]

    from app.gateway import authz

    monkeypatch.setattr(authz, "resolve_route_permissions_for_request", permissions)
    app = FastAPI()
    app.post("/exchange")(hzy.hzy_exchange)
    app.include_router(auth.router)

    async def exercise():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            response = await client.post(
                "/exchange", json={"code": "mock:昵称:13800000000"}
            )
            assert response.status_code == 200
            payload = response.json()["data"]
            assert "email" not in payload["user"]
            assert (
                "accessToken" not in response.text
                and "refreshToken" not in response.text
            )
            who = await client.get("/api/v1/auth/me")
            assert who.status_code == 200
            assert who.json()["id"] == payload["user"]["id"]
            assert who.json()["email"] is None
            user = await deps.get_current_user_from_access_token(payload["token"])
            assert str(user.id) == payload["user"]["id"]
            again = await client.post(
                "/exchange", json={"code": "mock:昵称:13800000000"}
            )
            assert again.json()["data"]["user"]["id"] == str(user.id)
            assert await repo.count_users() == 1
            user.token_version += 1
            await repo.update_user(user)
            with pytest.raises(HTTPException):
                await deps.get_current_user_from_access_token(payload["token"])
            await repo.set_disabled(str(user.id), True)
            denied = await client.post(
                "/exchange", json={"code": "mock:昵称:13800000000"}
            )
            assert denied.status_code == 403

    run(exercise())
