"""Business chat admission: one request, one debit, observable background run.

The framework owns run concurrency, idempotency, cancellation and checkpoints.
This module only couples its admission boundary to the product credit ledger.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, select, update
from sqlalchemy.exc import IntegrityError

from app.gateway.authz import require_permission
from app.gateway.deps import get_run_manager
from app.gateway.routers.thread_runs import create_run, get_run, list_runs
from app.gateway.run_models import RunCreateRequest
from deerflow.utils.file_io import await_drained
from deerflow.utils.thread_id import ThreadId
from prism_ext import conversations, credits
from prism_ext.business_db import Base, get_session

router = APIRouter(tags=["financial-chat"])

logger = logging.getLogger(__name__)

# Serialises hc debits inside one process. The CAS in admitted() already elects
# a single charger per key; this lock also keeps the recovery sweep from racing
# a normal admission on the same key.
_debit_lock = threading.Lock()


class ChatSubmission(Base):
    __tablename__ = "fin_chat_submission"
    id = Column(String(64), primary_key=True)  # hash(owner + request_id)
    user_id = Column(String(36), ForeignKey("fin_user.id"), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    status = Column(String(16), nullable=False, default="reserved")
    cost = Column(Integer, nullable=False)
    run_id = Column(String(64), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=datetime.now)


class ChatSubmitRequest(BaseModel):
    request_id: str = Field(min_length=16, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    conversation_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    question: str = Field(min_length=1, max_length=20000)
    display: str = Field(min_length=1, max_length=20000)
    charge_chat: bool = True


def submission_key(request_id: str) -> str:
    return hashlib.sha256(f"{credits._current_user()}:{request_id}".encode()).hexdigest()


def reserve(key: str, fingerprint: str, cost: int) -> None:
    """Create the admission receipt and pre-check the balance; no debit here.

    hc is the only ledger and has no refund endpoint, so the debit is deferred
    to admitted(). A rejected/aborted request never charges and needs no refund.
    Committing the PK is the concurrency gate: only one retry owns the receipt.
    """
    user = credits._current_user()
    with get_session() as db:
        row = db.get(ChatSubmission, key)
        if row is None:
            if cost:
                # hc outage must not break chat: the ledger degrades to free mode.
                try:
                    balance = credits.check_balance("chat_turn", user)
                except Exception:
                    logger.warning("chat_turn balance check unavailable for user=%s", user, exc_info=True)
                    balance = None
                if balance is not None and not balance.get("enough"):
                    raise HTTPException(402, detail={"error": "insufficient", "balance": balance.get("balance")})
            row = ChatSubmission(id=key, user_id=user, fingerprint=fingerprint, cost=cost)
            db.add(row)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                row = db.get(ChatSubmission, key)
            else:
                db.commit()
        if row is None or row.fingerprint != fingerprint or row.user_id != user:
            raise HTTPException(409, detail="请求编号与原问题不匹配，请新建一轮提问")
        if row.status == "rejected":
            raise HTTPException(409, detail="该次请求未被接纳，未扣除积分，请重新提问")


def reject(key: str) -> None:
    """A definitive admission rejection only voids the reservation.

    reserve() never debits, so there is nothing to refund; writing a refund
    record would corrupt the ledger. Never replay on timeout/500: those keep
    the receipt as reserved for the framework idempotency lookup.
    """
    with get_session() as db:
        db.execute(update(ChatSubmission).where(ChatSubmission.id == key, ChatSubmission.status == "reserved").values(status="rejected"))
        db.commit()


def _already_charged(key: str, user: str) -> bool:
    """fin_credit_record(ref_id=key) is the duplicate-charge guard across retries."""
    with get_session() as db:
        return db.scalar(
            select(credits.CreditRecord.id).where(
                credits.CreditRecord.scene == "chat_turn",
                credits.CreditRecord.ref_id == key,
                credits.CreditRecord.user_id == user,
            )
        ) is not None


def mark_debt(key: str) -> None:
    """A failed debit is visible as debt instead of silently looking 'settled'."""
    with get_session() as db:
        db.execute(
            update(ChatSubmission)
            .where(ChatSubmission.id == key, ChatSubmission.status == "admitted")
            .values(status="debit_pending")
        )
        db.commit()


def settle_debit(key: str, run_id: str, user: str) -> bool:
    """Charge one admitted run exactly once; never roll back an existing run.

    hc has no refund endpoint, so a failed debit is recorded as ``debit_pending``
    and picked up by retry_pending_debits(). ok=True/skipped=True means hc is down
    and the product intentionally runs in free mode — that is not a debt.
    """
    with _debit_lock:
        if _already_charged(key, user):
            return True
        try:
            result = credits.deduct("chat_turn", ref_id=key, remark="AI 对话", user=user)
        except Exception:
            logger.exception("chat_turn debit failed for request=%s run=%s", key, run_id)
            mark_debt(key)
            return False
        if not result.get("ok"):
            logger.warning("chat_turn debit rejected for request=%s run=%s: %s", key, run_id, result)
            mark_debt(key)
            return False
        return True


def admitted(key: str, run_id: str) -> None:
    """Commit the receipt via CAS, then debit exactly once for the admitted run."""
    with get_session() as db:
        changed = db.execute(
            update(ChatSubmission)
            .where(ChatSubmission.id == key, ChatSubmission.status == "reserved")
            .values(status="admitted", run_id=run_id)
        )
        row = db.get(ChatSubmission, key)
        cost = row.cost if row else 0
        debtor = row.user_id if row else ""
        db.commit()
    if changed.rowcount and cost:
        settle_debit(key, run_id, debtor)


def retry_pending_debits(limit: int = 20) -> dict:
    """Settle runs whose hc debit failed (outage / oversized requestId / crash).

    Called at the start of every chat submission and by the offline repair
    script. Each key is charged at most once thanks to the CAS in admitted()
    plus the fin_credit_record lookup in settle_debit().
    """
    with get_session() as db:
        rows = db.scalars(
            select(ChatSubmission).where(
                ChatSubmission.status == "debit_pending",
                ChatSubmission.cost > 0,
            ).limit(limit)
        ).all()
        pending = [(row.id, row.run_id, row.user_id) for row in rows]
    settled = 0
    for key, run_id, user in pending:
        if not settle_debit(key, run_id, user):
            continue
        with get_session() as db:
            db.execute(
                update(ChatSubmission)
                .where(ChatSubmission.id == key, ChatSubmission.status == "debit_pending")
                .values(status="admitted")
            )
            db.commit()
        settled += 1
    return {"pending": len(pending), "settled": settled}


def prior_run(key: str, fingerprint: str) -> str | None:
    with get_session() as db:
        previous = db.get(ChatSubmission, key)
        if previous and previous.fingerprint != fingerprint:
            raise HTTPException(409, detail="请求编号与原问题不匹配")
        # A debt does not invalidate the answer: the run already succeeded.
        if previous and previous.status in ("admitted", "debit_pending"):
            return previous.run_id
        # Empty string means a receipt exists (not yet debited) but admission's
        # outcome is unknown; the caller resolves it via framework idempotency.
        return "" if previous and previous.status == "reserved" else None


@router.post("/api/threads/{thread_id}/chat-runs")
@require_permission("runs", "create", owner_check=True, require_existing=True)
async def submit_chat(thread_id: ThreadId, body: ChatSubmitRequest, request: Request) -> dict:
    # Finish admission/bookkeeping even when the submitting browser disappears.
    # The model run itself is a separate background task, observed via GET.
    return await await_drained(_submit_chat(thread_id, body, request))


async def _submit_chat(thread_id: str, body: ChatSubmitRequest, request: Request) -> dict:
    # Heal earlier failed hc debits before admitting another paid turn. With no
    # debt this is a single indexed SELECT, so it adds no real latency.
    await asyncio.to_thread(retry_pending_debits)
    key = submission_key(body.request_id)
    fingerprint = hashlib.sha256(json.dumps({"thread": thread_id, **body.model_dump()}, sort_keys=True).encode()).hexdigest()
    previous_run = await asyncio.to_thread(prior_run, key, fingerprint)
    if previous_run:
        return (await get_run(thread_id, previous_run, request)).model_dump()
    runs = await list_runs(thread_id, request)
    if previous_run is not None:
        # The framework may have committed this run before receipt persistence
        # failed. Resolve it before checking a newer, unrelated active task.
        matching = next((run for run in runs if run.metadata.get("chat_request_id") == body.request_id), None)
        if matching:
            await asyncio.to_thread(admitted, key, matching.run_id)
            return matching.model_dump()
    active = next((r for r in runs if r.status in ("pending", "running")), None)
    if active and active.metadata.get("chat_request_id") != body.request_id:
        raise HTTPException(409, detail={"error": "active_run", "run_id": active.run_id})
    # Preserve the existing no-extra-chat-fee template-switch flow, while refusing
    # arbitrary free ordinary questions. Actual template fees remain in share.py.
    if not body.charge_chat and "复用已保存草稿" not in body.question:
        raise HTTPException(400, detail="普通提问需要按对话计费")
    cost = credits.scene_cost("chat_turn") if body.charge_chat else 0
    await asyncio.to_thread(reserve, key, fingerprint, cost)
    turn = {"id": body.request_id, "question": body.display, "status": "thinking", "answerText": "", "share": None, "steps": [], "startedAt": int(datetime.now().timestamp() * 1000)}
    # Make the thread mapping and question visible before the model starts. A
    # failed DB write here is pre-admission, so its reservation can be voided.
    try:
        await asyncio.to_thread(conversations.save_turn, body.conversation_id, thread_id, turn)
    except (ValueError, LookupError) as exc:
        await asyncio.to_thread(reject, key)
        raise HTTPException(409, detail=str(exc)) from None
    run_body = RunCreateRequest(
        input={"messages": [{"role": "user", "id": body.request_id, "content": body.question}]},
        config={"recursion_limit": 250, "configurable": {"model_name": "deepseek-chat", "thinking_enabled": False, "is_plan_mode": False}},
        metadata={"chat_request_id": body.request_id, "conversation_id": body.conversation_id, "display_question": body.display},
        stream_mode=["values", "messages-tuple"],
        on_disconnect="continue",
    )
    try:
        result = await create_run(thread_id, run_body, request, idempotency_key=key)
    except HTTPException as exc:
        if 400 <= exc.status_code < 500:
            await asyncio.to_thread(reject, key)
        raise
    # On unknown outcome/500 the caller retries the SAME key; no speculative
    # refund or new run is permitted across the two independent databases.
    await asyncio.to_thread(admitted, key, result.run_id)
    return result.model_dump()


@router.get("/api/threads/{thread_id}/chat-runs/{run_id}")
@require_permission("runs", "read", owner_check=True)
async def chat_status(thread_id: ThreadId, run_id: str, request: Request) -> dict:
    result = await get_run(thread_id, run_id, request)  # framework ownership gate
    record = await get_run_manager(request).get(run_id)
    return {**result.model_dump(), "error": str(record.error or "")[:1000] if record else ""}
