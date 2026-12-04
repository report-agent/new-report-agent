"""Search-cost regressions. All HTTP/LLM/rendering calls are fake."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from prism_ext import business_db, category_report, daily_report as pipeline, tools

budget = pipeline

DAY = date(2026, 11, 2)


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("BUSINESS_DB_BACKEND", "sqlite")
    monkeypatch.setenv(
        "BUSINESS_DB_URL", "sqlite:///" + (tmp_path / "reports.db").as_posix()
    )
    monkeypatch.setenv("PRISM_SEARCH_BASE_URL", "https://search.example")
    monkeypatch.setenv("PRISM_SEARCH_TOKEN", "test-token")
    monkeypatch.setenv("DAILY_REPORT_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("DAILY_REPORT_RETRY_SECONDS", "600")
    monkeypatch.setattr(tools, "_circuit_until", 0)
    engine = business_db.create_business_engine()
    business_db.initialize_schema(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(pipeline, "_get_session", factory)
    monkeypatch.setattr(pipeline, "_ingest_window_items", lambda *a: {})
    monkeypatch.setattr(
        category_report, "generate_category_reports", lambda *a, **kw: {"generated": 4}
    )
    yield factory
    engine.dispose()


def ready_for_retry(factory, kind="morning"):
    with factory() as db:
        db.execute(
            update(budget.FinDayReport)
            .where(
                budget.FinDayReport.kind == kind,
            )
            .values(last_attempt=datetime.now() - timedelta(hours=1))
        )
        db.commit()
    tools._circuit_until = 0


def good_results(*args, **kwargs):
    return {
        "Result": {
            "WebResults": [
                {
                    "Title": f"新闻{i}",
                    "Url": f"https://news.example/{i}",
                    "Summary": "摘要",
                    "PublishTime": "2026-11-02 10:00:00",
                }
                for i in range(3)
            ]
        }
    }


def mock_http(monkeypatch, status=500):
    calls = []
    original = httpx.Client

    def handle(request):
        calls.append(request)
        return httpx.Response(status, json={"error": "upstream error"})

    monkeypatch.setattr(
        tools.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handle), **kw),
    )
    return calls


def test_upstream_failure_stops_remaining_queries_and_other_requests(
    database, monkeypatch
):
    calls = mock_http(monkeypatch)
    assert not pipeline.collect_and_classify("morning", DAY)["ok"]
    assert len(calls) == 1
    assert pipeline.collect_and_classify("noon", DAY)["reason"] == "search_circuit_open"
    assert tools.prism_search("another query")["error_kind"] == "circuit_open"
    assert len(calls) == 1


def test_budget_survives_restart_and_all_triggers_share_it(database, monkeypatch):
    calls = mock_http(monkeypatch)
    pipeline.collect_and_classify("morning", DAY)
    ready_for_retry(database)
    # New session factory and reset process circuit simulate restart without losing DB budget.
    monkeypatch.setattr(pipeline, "_get_session", sessionmaker(bind=database.kw["bind"]))
    pipeline.collect_and_classify("morning", DAY)
    ready_for_retry(database)
    assert pipeline.collect_and_classify("morning", DAY)["reason"] == "attempt_limit"
    assert len(calls) == 2
    with database() as db:
        assert db.get(budget.FinDayReport, (DAY, "morning", 1)).attempts == 2


@pytest.mark.parametrize("missing", ["PRISM_SEARCH_TOKEN", "PRISM_SEARCH_BASE_URL"])
def test_missing_search_config_never_calls_network(database, monkeypatch, missing):
    calls = mock_http(monkeypatch)
    monkeypatch.delenv(missing)
    assert tools.prism_search("test")["error_kind"] == "configuration"
    assert calls == []


def test_malformed_success_response_opens_circuit(database, monkeypatch):
    calls = mock_http(monkeypatch, status=200)
    assert tools.prism_search("first")["error_kind"] == "service_unavailable"
    assert tools.prism_search("second")["error_kind"] == "circuit_open"
    assert len(calls) == 1


def test_category_failure_reuses_search_checkpoint(database, monkeypatch):
    calls = []
    monkeypatch.setattr(
        pipeline, "prism_search", lambda *a, **k: calls.append(a[0]) or good_results()
    )

    def fail(*a, **kw):
        raise RuntimeError("category insert failed")

    monkeypatch.setattr(category_report, "generate_category_reports", fail)
    assert not pipeline.collect_and_classify("morning", DAY)["ok"]
    assert len(calls) == 5
    ready_for_retry(database)
    monkeypatch.setattr(
        category_report, "generate_category_reports", lambda *a, **kw: {"generated": 4}
    )
    assert pipeline.collect_and_classify("morning", DAY)["ok"]
    assert len(calls) == 5


def test_partial_search_failure_only_retries_unfinished_queries(database, monkeypatch):
    from prism_ext import report_config

    calls = []

    def search(query, **kwargs):
        calls.append(query)
        return {"error": "temporary error"} if len(calls) == 2 else good_results()

    monkeypatch.setattr(pipeline, "prism_search", search)
    assert not pipeline.collect_and_classify("morning", DAY)["ok"]
    assert len(calls) == 2
    ready_for_retry(database)
    assert pipeline.collect_and_classify("morning", DAY)["ok"]
    assert len(calls) == 6
    assert calls.count(report_config.REPORT_QUERIES["morning"][0]) == 1


def test_report_queries_come_from_config(database, monkeypatch):
    from prism_ext import report_config

    with database() as db:
        report_config.set_value(db, "report_queries_morning", '["自定义 早间"]')
    calls = []
    monkeypatch.setattr(pipeline, "prism_search", lambda query, **kwargs: calls.append(query) or good_results())

    assert pipeline.collect_and_classify("morning", DAY)["ok"]
    assert calls == ["自定义 早间"]


def test_changed_queries_reset_content_checkpoint_without_resetting_attempts(database, monkeypatch):
    from prism_ext import report_config

    calls = []

    def search(query, **kwargs):
        calls.append(query)
        if len(calls) == 2:
            return {"error": "temporary error"}
        result = good_results()
        prefix = "old" if query in report_config.REPORT_QUERIES["morning"] else "new"
        for index, item in enumerate(result["Result"]["WebResults"]):
            item["Url"] = f"https://news.example/{prefix}/{index}"
        return result

    monkeypatch.setattr(pipeline, "prism_search", search)
    assert not pipeline.collect_and_classify("morning", DAY)["ok"]
    new_queries = ["新关键词 一", "新关键词 二"]
    with database() as db:
        report_config.set_value(db, "report_queries_morning", '["新关键词 一","新关键词 二"]')
    ready_for_retry(database)

    assert pipeline.collect_and_classify("morning", DAY)["ok"]
    assert calls == report_config.REPORT_QUERIES["morning"][:2] + new_queries
    cache = budget.cached("morning", DAY, database)
    assert cache["completed_queries"] == new_queries
    assert cache["query_signature"]
    assert len(cache["items"]) == 3
    assert all("/new/" in item["url"] for item in cache["items"])
    with database() as db:
        assert db.get(budget.FinDayReport, (DAY, "morning", 1)).attempts == 2


def test_generated_record_classified_and_idempotent(database, monkeypatch):
    calls = []
    monkeypatch.setattr(
        pipeline, "prism_search", lambda *a, **kw: calls.append(a[0]) or good_results()
    )
    assert pipeline.collect_and_classify("morning", DAY)["ok"]
    with database() as db:
        rec = pipeline._get_record(db, "morning", DAY)
        assert rec is not None and rec.status == "classified"
        assert rec.started_at is not None and rec.finished_at is not None
    # 重跑命中幂等短路，零额外搜索
    assert pipeline.collect_and_classify("morning", DAY)["cached"]
    assert len(calls) == 5


def test_generated_status_resumes_at_classification_without_search(database, monkeypatch):
    """generated 落库后崩溃：续跑只做分类选稿，不重复检索/入库。"""
    monkeypatch.setattr(
        pipeline, "prism_search", lambda *a, **k: pytest.fail("should not re-search")
    )
    monkeypatch.setattr(
        pipeline, "_ingest_window_items", lambda *a: pytest.fail("should not re-ingest")
    )
    with database() as db:
        db.add(
            budget.FinDayReport(
                report_date=DAY,
                kind="morning",
                status="generated",
                attempts=1,
                active=0,
                last_attempt=datetime.now() - timedelta(hours=1),
            )
        )
        db.commit()
    result = pipeline.collect_and_classify("morning", DAY)
    assert result["ok"] and result["status"] == "classified"
    with database() as db:
        rec = pipeline._get_record(db, "morning", DAY)
        assert rec is not None and rec.status == "classified"


def test_stale_generating_lock_is_reclaimed(database, monkeypatch):
    """上次进程崩溃留下 generating/active=1 僵死锁：本进程无在途生成时自动复位续跑。"""
    calls = []
    monkeypatch.setattr(
        pipeline, "prism_search", lambda *a, **k: calls.append(a[0]) or good_results()
    )
    with database() as db:
        db.add(
            budget.FinDayReport(
                report_date=DAY,
                kind="morning",
                status="generating",
                attempts=1,
                active=1,
                last_attempt=datetime.now() - timedelta(hours=1),
            )
        )
        db.commit()
    assert pipeline.collect_and_classify("morning", DAY)["ok"]
    with database() as db:
        rec = pipeline._get_record(db, "morning", DAY)
        assert rec is not None and rec.status == "classified"
        row = db.get(budget.FinDayReport, (DAY, "morning", 1))
        assert row.active == 0
    assert len(calls) == 5


def test_in_flight_lock_is_not_reclaimed(database, monkeypatch):
    """本进程确有在途生成时，generating 锁不能被抢走。"""
    pipeline._in_flight.add(("morning", DAY))
    try:
        with database() as db:
            db.add(
                budget.FinDayReport(
                    report_date=DAY,
                    kind="morning",
                    status="generating",
                    attempts=1,
                    active=1,
                    last_attempt=datetime.now(),
                )
            )
            db.commit()
        result = pipeline.collect_and_classify("morning", DAY)
        assert not result["ok"] and result["reason"] == "generating"
    finally:
        pipeline._in_flight.discard(("morning", DAY))


def test_concurrent_admission_only_claims_one_generation(database):
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda _: budget.claim("morning", DAY, None, database), range(2)
            )
        )
    assert sum(result["ok"] for result in results) == 1
    with database() as db:
        assert db.get(budget.FinDayReport, (DAY, "morning", 1)).attempts == 1


def test_cooldown_does_not_consume_additional_attempt(database):
    assert budget.claim("morning", DAY, None, database)["ok"]
    budget.finish("morning", DAY, database)
    assert (
        budget.claim("morning", DAY, "failed", database)["reason"] == "retry_cooldown"
    )
    with database() as db:
        assert db.get(budget.FinDayReport, (DAY, "morning", 1)).attempts == 1


def test_new_day_has_separate_budget(database):
    assert budget.claim("morning", DAY, None, database)["ok"]
    assert budget.claim("morning", DAY + timedelta(days=1), None, database)["ok"]


def test_normal_three_editions_use_thirteen_searches_and_cached_reruns_use_zero(
    database, monkeypatch
):
    from prism_ext import report_config

    calls = []

    def search(query, **kwargs):
        calls.append(query)
        kind = next(
            k for k, queries in report_config.REPORT_QUERIES.items() if query in queries
        )
        result = good_results()
        for item in result["Result"]["WebResults"]:
            item["PublishTime"] = datetime.combine(
                DAY, pipeline._hm(kind, "window_end")
            ).isoformat()
        return result

    monkeypatch.setattr(pipeline, "prism_search", search)
    for kind in pipeline.REPORT_KINDS:
        assert pipeline.collect_and_classify(kind, DAY)["ok"]
    assert len(calls) == 13
    for kind in pipeline.REPORT_KINDS:
        assert pipeline.collect_and_classify(kind, DAY)["cached"]
    assert len(calls) == 13


@pytest.mark.parametrize("status", [None, "pending", "failed", "generating", "generated", "classified"])
@pytest.mark.parametrize("seconds", [-1, 0, 30, 60, 600, 3600])
def test_scheduled_generation_only_in_fixed_minute(monkeypatch, status, seconds):
    fetch_at = datetime(2026, 11, 6, 7, 40)
    monkeypatch.setattr(pipeline, "_scheduler_started_at", fetch_at - timedelta(hours=1))
    assert pipeline._should_generate_report(status, fetch_at, fetch_at + timedelta(seconds=seconds)) == (
        status in (None, "pending") and 0 <= seconds < 60
    )


def test_scheduler_does_not_catch_up_after_restart(monkeypatch):
    fetch_at = datetime(2026, 11, 6, 7, 40)
    monkeypatch.setattr(pipeline, "_scheduler_started_at", fetch_at + timedelta(seconds=10))
    assert not pipeline._should_generate_report(None, fetch_at, fetch_at + timedelta(seconds=30))


@pytest.mark.parametrize("enabled", [None, "false", "0", "no", "", "unexpected"])
def test_scheduler_requires_explicit_enable(monkeypatch, enabled):
    if enabled is None:
        monkeypatch.delenv("DAILY_REPORT_SCHEDULER_ENABLED", raising=False)
    else:
        monkeypatch.setenv("DAILY_REPORT_SCHEDULER_ENABLED", enabled)
    monkeypatch.setattr(pipeline, "_scheduler_started", False)
    monkeypatch.setattr(pipeline.threading, "Thread", lambda **kwargs: pytest.fail("scheduler started"))
    pipeline.start_scheduler()
    assert not pipeline._scheduler_started


def test_failed_reports_are_not_retried_by_scheduler_ticks(database, monkeypatch):
    from prism_ext import subscription

    with database() as db:
        for kind in pipeline.REPORT_KINDS:
            db.add(budget.FinDayReport(report_date=DAY, kind=kind, status="failed"))
        db.commit()
    monkeypatch.setattr(pipeline, "_scheduler_started_at", datetime.combine(DAY, datetime.min.time()))
    monkeypatch.setattr(pipeline, "_last_retry_minute", None)
    monkeypatch.setattr(pipeline, "collect_and_classify", lambda *a: pytest.fail("failed slot retried"))
    for name in ("prepare_slot_tasks", "dispatch_slot_push", "retry_failed_pushes"):
        monkeypatch.setattr(subscription, name, lambda *a: None)

    class Clock(datetime):
        current = datetime.combine(DAY, datetime.min.time())

        @classmethod
        def now(cls):
            return cls.current

    monkeypatch.setattr(pipeline, "datetime", Clock)
    for hour in (8, 12, 18, 23):
        for minute in (0, 10, 20, 30, 40, 50):
            Clock.current = datetime.combine(DAY, datetime.min.time()).replace(hour=hour, minute=minute)
            pipeline._tick()


def test_mysql_exclusive_lock_rejects_other_machines_until_release():
    from types import SimpleNamespace

    shared = SimpleNamespace(locked=False, connections=[])

    class FakeConnection:
        def __init__(self):
            self.closed = False
            shared.connections.append(self)

        def scalar(self, statement, params):
            sql = str(statement)
            if "GET_LOCK" in sql:
                if shared.locked:
                    return 0
                shared.locked = True
                return 1
            if "RELEASE_LOCK" in sql:
                shared.locked = False
                return 1
            raise AssertionError(sql)

        def close(self):
            self.closed = True

    engine = SimpleNamespace(
        dialect=SimpleNamespace(name="mysql"),
        url=SimpleNamespace(database="finance_test"),
        connect=lambda: FakeConnection(),
    )

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get_bind(self):
            return engine

    def factory():
        return FakeSession()

    with budget.exclusive_lock("report:2026-11-02:morning", factory) as acquired:
        assert acquired is True
        with budget.exclusive_lock("report:2026-11-02:morning", factory) as second:
            assert second is False
        assert shared.locked is True
    assert shared.locked is False
    assert all(connection.closed for connection in shared.connections)

    with budget.exclusive_lock("report:2026-11-02:morning", factory) as reacquired:
        assert reacquired is True
    with pytest.raises(RuntimeError, match="stop"):
        with budget.exclusive_lock("report:2026-11-02:morning", factory):
            raise RuntimeError("stop")
    assert shared.locked is False


def test_pipeline_does_not_run_when_another_machine_holds_lock(database, monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def unavailable(*args, **kwargs):
        yield False

    monkeypatch.setattr(budget, "exclusive_lock", unavailable)
    monkeypatch.setattr(pipeline, "prism_search", lambda *a, **kw: pytest.fail("duplicate search"))
    result = pipeline.collect_and_classify("morning", DAY)
    assert result["ok"] is False and result["reason"] == "generating"
    with database() as db:
        assert pipeline._get_record(db, "morning", DAY) is None


def test_scheduler_tick_skips_when_another_machine_holds_lock(monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def unavailable(*args, **kwargs):
        yield False

    monkeypatch.setattr(budget, "exclusive_lock", unavailable)
    monkeypatch.setattr(pipeline, "_tick_locked", lambda: pytest.fail("duplicate scheduler tick"))
    pipeline._tick()
