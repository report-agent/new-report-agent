"""Offline chat admission/recovery regressions; no real account or model calls."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from prism_ext import chat_runs as chat
from prism_ext import conversations, credits
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def database(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"timeout": 30}
    )
    chat.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(chat, "get_session", factory)
    monkeypatch.setattr(credits, "_get_session", factory)
    monkeypatch.setattr(conversations, "_get_session", factory)
    monkeypatch.setattr(credits, "_current_user", lambda: "sync@example.org")
    monkeypatch.setattr(conversations, "_current_user", lambda: "sync@example.org")
    yield factory
    engine.dispose()


def test_concurrent_retries_debit_once(database):
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: chat.reserve("request", "same-body", 1), range(12)))
    assert credits.get_balance()["balance"] == 199
    with database() as db:
        assert len(db.scalars(select(credits.CreditRecord)).all()) == 1


def test_changed_request_is_rejected_without_second_debit(database):
    chat.reserve("request", "first", 1)
    with pytest.raises(HTTPException) as error:
        chat.reserve("request", "different", 1)
    assert error.value.status_code == 409
    assert credits.get_balance()["balance"] == 199


def test_insufficient_balance_rolls_back_reservation(database):
    with pytest.raises(HTTPException) as error:
        chat.reserve("request", "same", 201)
    assert error.value.status_code == 402
    with database() as db:
        assert db.get(chat.ChatSubmission, "request") is None


def test_concurrent_rejections_refund_once(database):
    chat.reserve("request", "same", 1)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _: chat.reject("request"), range(12)))
    assert credits.get_balance()["balance"] == 200
    with database() as db:
        assert (
            len(
                db.scalars(
                    select(credits.CreditRecord).where(
                        credits.CreditRecord.scene == "chat_refund"
                    )
                ).all()
            )
            == 1
        )


def test_admitted_run_cannot_be_refunded_by_late_rejection(database):
    chat.reserve("request", "same", 1)
    chat.admitted("request", "run")
    chat.reject("request")
    assert credits.get_balance()["balance"] == 199


def request_body():
    return chat.ChatSubmitRequest(
        request_id="a" * 32,
        conversation_id="conversation",
        question="test question",
        display="test question",
    )


def test_other_device_active_run_does_not_charge(database, monkeypatch):
    async def runs(*args):
        return [SimpleNamespace(status="running", run_id="original", metadata={})]

    monkeypatch.setattr(chat, "list_runs", runs)
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            chat.submit_chat.__wrapped__("thread", request_body(), SimpleNamespace())
        )
    assert error.value.detail == {"error": "active_run", "run_id": "original"}
    assert credits.get_balance()["balance"] == 200


def test_admission_race_refunds_but_unknown_outcome_keeps_key(database, monkeypatch):
    async def runs(*args):
        return []

    async def busy(*args, **kwargs):
        raise HTTPException(409, "thread busy")

    monkeypatch.setattr(chat, "list_runs", runs)
    monkeypatch.setattr(chat, "create_run", busy)
    with pytest.raises(HTTPException):
        asyncio.run(
            chat.submit_chat.__wrapped__("thread", request_body(), SimpleNamespace())
        )
    assert credits.get_balance()["balance"] == 200


def test_unknown_admission_outcome_reuses_request_and_run(database, monkeypatch):
    keys = []

    async def runs(*args):
        return []

    async def timeout(*args, **kwargs):
        keys.append(kwargs["idempotency_key"])
        raise TimeoutError("unknown result")

    monkeypatch.setattr(chat, "list_runs", runs)
    monkeypatch.setattr(chat, "create_run", timeout)
    with pytest.raises(TimeoutError):
        asyncio.run(
            chat.submit_chat.__wrapped__("thread", request_body(), SimpleNamespace())
        )
    assert credits.get_balance()["balance"] == 199

    async def accepted(*args, **kwargs):
        keys.append(kwargs["idempotency_key"])
        assert args[1].on_disconnect == "continue"
        assert args[1].input["messages"][0]["id"] == "a" * 32
        return SimpleNamespace(
            run_id="original-run", model_dump=lambda: {"run_id": "original-run"}
        )

    monkeypatch.setattr(chat, "create_run", accepted)
    result = asyncio.run(
        chat.submit_chat.__wrapped__("thread", request_body(), SimpleNamespace())
    )
    assert result["run_id"] == "original-run" and len(set(keys)) == 1
    assert credits.get_balance()["balance"] == 199


def test_stale_device_cannot_erase_completed_answer(database):
    conversations.save_turn(
        "conv",
        "thread",
        {"id": "turn", "question": "Q", "status": "done", "answerText": "complete"},
    )
    for status in ("thinking", "streaming", "error"):
        conversations.save_turn(
            "conv", "thread", {"id": "turn", "status": status, "answerText": ""}
        )
    turn = conversations.get_turns("conv")["items"][0]
    assert turn["answerText"] == "complete" and turn["status"] == "done"


def test_admitted_retry_returns_existing_receipt_without_new_admission(
    database, monkeypatch
):
    body = request_body()
    import hashlib
    import json

    fingerprint = hashlib.sha256(
        json.dumps({"thread": "thread", **body.model_dump()}, sort_keys=True).encode()
    ).hexdigest()
    key = chat.submission_key(body.request_id)
    chat.reserve(key, fingerprint, 1)
    chat.admitted(key, "existing-run")

    async def existing(thread, run_id, request):
        assert (thread, run_id) == ("thread", "existing-run")
        return SimpleNamespace(
            model_dump=lambda: {"run_id": run_id, "status": "success"}
        )

    async def unexpected(*args, **kwargs):
        pytest.fail("an admitted retry must not enter admission again")

    monkeypatch.setattr(chat, "get_run", existing)
    monkeypatch.setattr(chat, "create_run", unexpected)
    monkeypatch.setattr(chat, "list_runs", unexpected)
    result = asyncio.run(
        chat.submit_chat.__wrapped__("thread", body, SimpleNamespace())
    )
    assert result["run_id"] == "existing-run"
    assert credits.get_balance()["balance"] == 199


def test_reserved_receipt_recovers_finished_run_even_if_another_run_is_active(
    database, monkeypatch
):
    import hashlib
    import json

    body = request_body()
    fingerprint = hashlib.sha256(
        json.dumps({"thread": "thread", **body.model_dump()}, sort_keys=True).encode()
    ).hexdigest()
    key = chat.submission_key(body.request_id)
    chat.reserve(key, fingerprint, 1)

    async def runs(*args):
        return [
            SimpleNamespace(
                status="running",
                run_id="newer",
                metadata={"chat_request_id": "different"},
            ),
            SimpleNamespace(
                status="success",
                run_id="original",
                metadata={"chat_request_id": body.request_id},
                model_dump=lambda: {"run_id": "original", "status": "success"},
            ),
        ]

    async def unexpected(*args, **kwargs):
        pytest.fail("recovery must not admit another run")

    monkeypatch.setattr(chat, "list_runs", runs)
    monkeypatch.setattr(chat, "create_run", unexpected)
    result = asyncio.run(
        chat.submit_chat.__wrapped__("thread", body, SimpleNamespace())
    )
    assert result["run_id"] == "original"
    with database() as db:
        assert db.get(chat.ChatSubmission, key).status == "admitted"
    assert credits.get_balance()["balance"] == 199
