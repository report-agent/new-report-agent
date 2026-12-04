"""Optional SQL/concurrency checks, only on an explicitly disposable MySQL DB."""

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import MetaData, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import registry, sessionmaker

from deerflow_storage import MySQLProvider
from prism_ext import daily_report as budget


def test_mysql_budget_admission_and_checkpoints_survive_new_sessions(monkeypatch):
    url = os.getenv("REPORT_BUDGET_TEST_MYSQL_URL")
    if not url:
        pytest.skip("Set REPORT_BUDGET_TEST_MYSQL_URL to a disposable MySQL database")
    monkeypatch.setenv("DAILY_REPORT_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("DAILY_REPORT_RETRY_SECONDS", "60")
    engine = MySQLProvider().engine(make_url(url))
    table = budget.FinDayReport.__table__.to_metadata(
        MetaData(), name="test_report_budget_" + uuid.uuid4().hex
    )

    class BudgetClone:
        pass

    registry().map_imperatively(BudgetClone, table)
    monkeypatch.setattr(budget, "FinDayReport", BudgetClone)
    table.create(engine)
    factory = sessionmaker(bind=engine)
    day = date(2026, 11, 2)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _: budget.claim("morning", day, None, factory), range(2)
                )
            )
        assert sum(result["ok"] for result in results) == 1
        budget.checkpoint(
            "morning", day, {"completed_queries": ["first"], "items": []}, factory
        )
        budget.finish("morning", day, factory)
        assert budget.cached("morning", day, sessionmaker(bind=engine))[
            "completed_queries"
        ] == ["first"]
        with factory() as db:
            db.execute(
                update(table).values(last_attempt=datetime.now() - timedelta(hours=1))
            )
            db.commit()
        assert budget.claim("morning", day, "failed", sessionmaker(bind=engine))["ok"]
        budget.finish("morning", day, factory)
        assert (
            budget.claim("morning", day, "failed", factory)["reason"] == "attempt_limit"
        )
    finally:
        table.drop(engine)
        engine.dispose()
