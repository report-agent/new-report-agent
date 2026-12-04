"""Email-free product user repository with async, cancellation-safe boundaries."""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import contextmanager
from datetime import UTC

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.gateway.auth.models import User
from app.gateway.auth.repositories.base import LastActiveAdminError, LastAdminRemainsError, UserNotFoundError, UserRepository
from deerflow.utils.file_io import await_drained
from prism_ext.business_db import get_session
from prism_ext.identity import FinUser, FinUserPreference


def _principal(row: FinUser) -> User:
    created = row.created_at
    return User(
        id=row.id,
        username=row.username,
        nickname=row.nickname,
        external_user_id=row.external_user_id,
        password_hash=row.password_hash,
        system_role=row.system_role,
        created_at=created if created.tzinfo else created.replace(tzinfo=UTC),
        oauth_provider=None if row.platform == "local" else row.platform,
        oauth_id=row.external_user_id,
        needs_setup=bool(row.needs_setup),
        token_version=row.token_version,
        disabled=row.status != "active",
    )


class MySQLUserRepository(UserRepository):
    """Sync business sessions run in workers; writes drain before cancellation."""

    email_free = True

    def __init__(self, session_factory=None):
        if session_factory is None:
            from prism_ext.business_db import database_url

            url = database_url()
            if url.get_backend_name() != "mysql" or url.database != "fin_daily_agent":
                raise RuntimeError("产品账户必须使用 MySQL fin_daily_agent，不会回退 SQLite 或旧业务库")
        self._factory = session_factory or get_session

    async def _read(self, function, *args):
        return await asyncio.to_thread(function, *args)

    async def _write(self, function, *args):
        return await await_drained(asyncio.to_thread(function, *args))

    def _lookup(self, field, value):
        with self._factory() as db:
            row = db.scalar(select(FinUser).where(field == value))
            return _principal(row) if row is not None else None

    async def get_user_by_id(self, user_id):
        return await self._read(self._lookup, FinUser.id, str(user_id))

    async def get_user_by_username(self, username):
        return await self._read(self._lookup, FinUser.username, username.strip().lower())

    async def get_user_by_email(self, email):
        # Required legacy interface; an email is never an account lookup key.
        return None

    async def get_user_by_oauth(self, provider, oauth_id):
        def lookup():
            with self._factory() as db:
                row = db.scalar(select(FinUser).where(FinUser.platform == provider, FinUser.external_user_id == str(oauth_id)))
                return _principal(row) if row is not None else None

        return await self._read(lookup)

    def _insert(self, db, user):
        platform = user.oauth_provider or "local"
        if platform == "local" and not user.username:
            raise ValueError("本地账户需要用户名")
        if platform != "local" and not user.oauth_id:
            raise ValueError("平台账户需要平台用户 ID")
        row = FinUser(
            id=str(user.id),
            platform=platform,
            external_user_id=user.oauth_id,
            username=user.username.strip().lower() if user.username else None,
            nickname=user.nickname or "",
            password_hash=user.password_hash,
            system_role=user.system_role,
            needs_setup=int(user.needs_setup),
            token_version=user.token_version,
            status="disabled" if user.disabled else "active",
            created_at=user.created_at.astimezone(UTC).replace(tzinfo=None),
        )
        db.add(row)
        try:
            db.flush()
        except IntegrityError as exc:
            code = getattr(getattr(exc, "orig", None), "args", (None,))[0]
            db.rollback()
            if code == 1062 or "UNIQUE constraint failed" in str(getattr(exc, "orig", "")):
                raise ValueError("用户或平台身份已存在") from None
            raise
        return _principal(row)

    async def create_user(self, user):
        def write():
            with self._factory() as db:
                result = self._insert(db, user)
                db.commit()
                return result

        return await self._write(write)

    @contextmanager
    def _admin_session(self):
        with self._factory() as db:
            lease = None
            try:
                engine = db.get_bind()
                if engine.dialect.name == "mysql":
                    lease = engine.connect()
                    name = "fin_user_admin_" + hashlib.sha256(str(engine.url.database).encode()).hexdigest()[:24]
                    if lease.scalar(text("SELECT GET_LOCK(:name, 10)"), {"name": name}) != 1:
                        raise RuntimeError("用户管理操作繁忙，请稍后重试")
                elif engine.dialect.name == "sqlite":
                    # Explicit isolated test fixtures; never a runtime fallback.
                    db.execute(text("BEGIN IMMEDIATE"))
                else:
                    raise RuntimeError("Unsupported product user database")
                yield db
            finally:
                if lease is not None:
                    try:
                        lease.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": name})
                    finally:
                        lease.close()

    async def create_first_admin(self, user):
        def write():
            with self._admin_session() as db:
                if db.scalar(select(func.count()).select_from(FinUser).where(FinUser.system_role == "admin")):
                    return None
                result = self._insert(db, user)
                db.commit()
                return result

        return await self._write(write)

    async def _manage(self, user_id, field, value):
        def write():
            with self._admin_session() as db:
                row = db.get(FinUser, str(user_id))
                if row is None:
                    raise UserNotFoundError("User not found")
                if row.platform == "legacy" and field == "status" and value == "active":
                    raise ValueError("历史归档所有者不能启用登录")
                if field == "system_role" and row.system_role == "admin" and value != "admin":
                    count = db.scalar(select(func.count()).select_from(FinUser).where(FinUser.system_role == "admin"))
                    if count <= 1:
                        raise LastAdminRemainsError("Cannot demote last admin")
                    if row.status == "active" and db.scalar(select(func.count()).select_from(FinUser).where(FinUser.system_role == "admin", FinUser.status == "active")) <= 1:
                        raise LastActiveAdminError("Cannot remove last active admin")
                if field == "status" and value != "active" and row.system_role == "admin" and row.status == "active":
                    if db.scalar(select(func.count()).select_from(FinUser).where(FinUser.system_role == "admin", FinUser.status == "active")) <= 1:
                        raise LastActiveAdminError("Cannot disable last active admin")
                setattr(row, field, value)
                db.commit()
                return _principal(row)

        return await self._write(write)

    async def set_disabled(self, user_id, disabled):
        return await self._manage(user_id, "status", "disabled" if disabled else "active")

    async def update_system_role(self, user_id, system_role):
        return await self._manage(user_id, "system_role", system_role)

    async def update_user(self, user):
        def write():
            with self._factory() as db:
                row = db.get(FinUser, str(user.id))
                if row is None:
                    raise UserNotFoundError("User not found")
                # Credential updates cannot restore stale role/disable/profile state.
                row.password_hash = user.password_hash
                row.needs_setup = int(user.needs_setup)
                row.token_version = user.token_version
                db.commit()
                return _principal(row)

        return await self._write(write)

    async def list_users(self):
        def read():
            with self._factory() as db:
                return [_principal(row) for row in db.scalars(select(FinUser).order_by(FinUser.created_at, FinUser.id))]

        return await self._read(read)

    async def list_user_ids(self):
        return [str(user.id) for user in await self.list_users()]

    async def count_users(self):
        def read():
            with self._factory() as db:
                return db.scalar(select(func.count()).select_from(FinUser))

        return await self._read(read)

    async def count_admin_users(self):
        def read():
            with self._factory() as db:
                return db.scalar(select(func.count()).select_from(FinUser).where(FinUser.system_role == "admin"))

        return await self._read(read)

    async def get_preferences(self, user_id):
        def read():
            with self._factory() as db:
                return dict(db.execute(select(FinUserPreference.key, FinUserPreference.value).where(FinUserPreference.user_id == user_id)).all())

        return await self._read(read)

    async def patch_preferences(self, user_id, values):
        def write():
            from prism_ext.database_providers import upsert

            with self._factory() as db:
                for key, value in values.items():
                    db.execute(upsert(FinUserPreference.__table__, {"user_id": user_id, "key": key, "value": value}, {"value": value}, db.get_bind().dialect.name))
                db.commit()

        return await self._write(write)
