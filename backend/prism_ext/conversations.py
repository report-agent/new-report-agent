"""Persistent UI conversations, independent of model context compaction."""
from __future__ import annotations

import json
import threading
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, select

from prism_ext.business_db import LONG_TEXT
from prism_ext.credits import _current_user
from prism_ext.identity import FinUser  # noqa: F401 -- register account FK target before isolated create_all
from prism_ext.ingest import _Base, _get_session

# Bounded stripes serialize one conversation's autosaves without blocking all users.
# These remain process-local; multi-instance writes need database coordination.
_write_locks = tuple(threading.RLock() for _ in range(64))


class Conversation(_Base):
    __tablename__ = 'fin_ui_conversation'
    id = Column(String(64), primary_key=True)
    user_id = Column(String(36), ForeignKey("fin_user.id"), nullable=False)
    title = Column(String(160), nullable=False, default='新对话')
    thread_id = Column(String(64), nullable=False, default='')
    updated_at = Column(DateTime, nullable=False, default=datetime.now)
    # Covers the owner-filtered newest-conversation lookup.
    __table_args__ = (Index('ix_ui_conversation_owner_updated', 'user_id', 'updated_at'),)


class ConversationTurn(_Base):
    __tablename__ = 'fin_ui_conversation_turn'
    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String(64), nullable=False)
    turn_key = Column(String(64), nullable=False)
    payload = Column(LONG_TEXT, nullable=False)
    # Idempotent saves; ordered index supports backward keyset pagination.
    __table_args__ = (
        UniqueConstraint('conversation_id', 'turn_key', name='uq_ui_conversation_turn'),
        Index('ix_ui_conversation_turn_page', 'conversation_id', 'id'),
    )


def list_conversations() -> list[dict]:
    with _get_session() as db:
        rows = db.scalars(select(Conversation).where(Conversation.user_id == _current_user()).order_by(Conversation.updated_at.desc()).limit(100)).all()
        return [{'id': r.id, 'title': r.title, 'thread_id': r.thread_id, 'updated_at': r.updated_at.isoformat()} for r in rows]


def save_turn(session_id: str, thread_id: str, turn: dict) -> None:
    with _write_locks[hash(session_id) % len(_write_locks)]:
        _save_turn(session_id, thread_id, turn)


def _save_turn(session_id: str, thread_id: str, turn: dict) -> None:
    key = str(turn.get('id') or '')
    if not key or len(key) > 64:
        raise ValueError('invalid turn id')
    with _get_session() as db:
        session = db.get(Conversation, session_id)
        if session and session.user_id != _current_user():
            raise LookupError('Conversation not found')
        if session is None:
            session = Conversation(id=session_id, user_id=_current_user(), title=str(turn.get('question') or '新对话')[:160])
            db.add(session)
        session.updated_at = datetime.now()
        if thread_id:
            if session.thread_id and session.thread_id != thread_id:
                raise ValueError('会话线程不匹配')
            session.thread_id = thread_id
        row = db.scalar(select(ConversationTurn).where(ConversationTurn.conversation_id == session_id, ConversationTurn.turn_key == key))
        if row is None:
            row = ConversationTurn(conversation_id=session_id, turn_key=key)
            db.add(row)
        else:
            previous = json.loads(row.payload)
            # A stale device must not erase an already completed answer.
            if previous.get('status') == 'done' and turn.get('status') != 'done':
                return
            if previous.get('status') in ('done', 'error', 'stopped') and turn.get('status') in ('thinking', 'streaming'):
                return
        row.payload = json.dumps(turn, ensure_ascii=False)
        db.commit()


def get_turns(session_id: str, before: int | None = None, limit: int = 10) -> dict:
    with _get_session() as db:
        session = db.get(Conversation, session_id)
        if session is None or session.user_id != _current_user():
            raise LookupError('Conversation not found')
        query = select(ConversationTurn).where(ConversationTurn.conversation_id == session_id)
        if before is not None:
            query = query.where(ConversationTurn.id < before)
        rows = db.scalars(query.order_by(ConversationTurn.id.desc()).limit(limit + 1)).all()
        more = len(rows) > limit
        rows = rows[:limit]
        return {'thread_id': session.thread_id, 'items': [dict(json.loads(r.payload), history_id=r.id) for r in reversed(rows)], 'before': rows[-1].id if more and rows else None}
