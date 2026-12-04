"""Product accounts and platform identities; no email-based ownership."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME

from prism_ext.business_db import Base

TIMESTAMP = DateTime().with_variant(DATETIME(fsp=6), "mysql")


class FinUser(Base):
    __tablename__ = "fin_user"
    __table_args__ = (UniqueConstraint("platform", "external_user_id", name="uq_fin_user_platform_subject"),)

    id = Column(String(36), primary_key=True)
    platform = Column(String(32), nullable=False, default="local")
    external_user_id = Column(String(64), nullable=True)
    username = Column(String(64), nullable=True, unique=True)
    nickname = Column(String(128), nullable=False, default="")
    avatar = Column(String(1024), nullable=False, default="")
    phone = Column(String(32), nullable=False, default="")
    system_role = Column(String(32), nullable=False, default="user")
    status = Column(String(16), nullable=False, default="active")
    password_hash = Column(String(255), nullable=True)
    needs_setup = Column(SmallInteger, nullable=False, default=0)
    token_version = Column(Integer, nullable=False, default=0)
    created_at = Column(TIMESTAMP, nullable=False, default=lambda: datetime.now(UTC).replace(tzinfo=None))
    last_login_at = Column(TIMESTAMP, nullable=True)


class HzyToken(Base):
    __tablename__ = "fin_hzy_token"

    user_id = Column(String(36), ForeignKey("fin_user.id"), primary_key=True)
    access_enc = Column(Text, nullable=False)
    refresh_enc = Column(Text, nullable=False)
    access_exp = Column(TIMESTAMP, nullable=False)
    refresh_exp = Column(TIMESTAMP, nullable=False)
    updated_at = Column(TIMESTAMP, default=datetime.now, onupdate=datetime.now, nullable=False)
    last_refresh_at = Column(TIMESTAMP, nullable=True)
    refresh_fail_at = Column(TIMESTAMP, nullable=True)
    refresh_fail_msg = Column(String(255), nullable=False, default="")


class FinUserPreference(Base):
    __tablename__ = "fin_user_preference"
    user_id = Column(String(36), ForeignKey("fin_user.id"), primary_key=True)
    key = Column(String(40), primary_key=True)
    value = Column(JSON, nullable=True)


def current_user_id() -> str:
    from deerflow.runtime.user_context import get_current_user

    user = get_current_user()
    if user is None or not getattr(user, "id", None):
        raise PermissionError("请先登录")
    return str(UUID(str(user.id)))


def platform_identity(user_id: str) -> dict | None:
    from prism_ext.business_db import get_session

    with get_session() as db:
        row = db.get(FinUser, str(UUID(str(user_id))))
        if row is None or row.platform != "hzy":
            return None
        return {"id": row.external_user_id, "nickname": row.nickname, "avatar": row.avatar, "phone": row.phone}
