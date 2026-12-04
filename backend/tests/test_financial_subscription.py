"""分类日报生成、个人过滤、推送任务与缓存回退的离线回归。"""

import importlib
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture()
def db_session(monkeypatch, tmp_path):
    from prism_ext import business_db

    for module_name in ("prism_ext.daily_report", "prism_ext.ingest", "prism_ext.subscription", "prism_ext.category_report", "prism_ext.report_config"):
        importlib.import_module(module_name)

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)  # 质量评分不得触网
    monkeypatch.setattr(
        "prism_ext.ingest.ingest_keyword",
        lambda *args, **kwargs: {"error": "测试禁用真实搜索"},
        raising=False,
    )
    monkeypatch.setenv("BUSINESS_DB_BACKEND", "sqlite")
    monkeypatch.setenv("BUSINESS_DB_URL", f"sqlite:///{(tmp_path / 'subscription.db').as_posix()}")
    monkeypatch.setattr(business_db, "_database", None)
    engine = create_engine(f"sqlite:///{(tmp_path / 'subscription.db').as_posix()}")
    business_db.Base.metadata.create_all(engine)
    from prism_ext.report_config import seed_defaults

    seed_defaults(engine)
    session_factory = sessionmaker(bind=engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _article(article_id, day, publish_at, category="bank"):
    from prism_ext.ingest import FinArticle

    return FinArticle(
        id=article_id,
        batch_no="test",
        keyword="测试",
        title=f"文章{article_id}",
        site_name="测试来源",
        source_url=f"https://example.com/{article_id}",
        url_hash=f"{article_id:032x}",
        snippet="摘要",
        summary="摘要",
        content=None,
        publish_time=publish_at,
        logo_url="",
        rank_score="0",
        auth_info_des="",
        auth_info_level=0,
        fetch_date=day,
        rewritten=1,
        article_type=1,
        category=category,
        is_deleted=0,
    )


def _seed_morning(db, day):
    from prism_ext import category_report, subscription

    start, _ = subscription.report_window("morning", day)
    for article_id, minutes, category in (
        (101, 50, "bank"),
        (103, 40, "bank"),
        (104, 30, "bank"),
        (102, 60, "macro"),
        (105, 20, "macro"),
        (106, 10, "macro"),
    ):
        db.add(_article(article_id, day, start + timedelta(minutes=minutes), category))
    db.commit()
    return category_report.generate_category_reports(db, "morning", day)


def test_generate_category_reports_is_idempotent(db_session, monkeypatch):
    from prism_ext import category_report

    day = date.today()
    first = _seed_morning(db_session, day)

    def unexpected_model_call(*args, **kwargs):
        raise AssertionError("无新文章时不应重复调用模型")

    monkeypatch.setattr(category_report, "_deepseek_json", unexpected_model_call, raising=False)
    second = category_report.generate_category_reports(db_session, "morning", day)
    assert first["generated"] == 2
    assert second["category_report_ids"] == first["category_report_ids"]

    content = category_report.articles_response(db_session, first["category_report_ids"])
    assert content["kind"] == "morning"
    assert [section["category_key"] for section in content["sections"]] == ["macro", "bank"]
    assert [item["article_id"] for section in content["sections"] for item in section["items"]] == [102, 105, 106, 101, 103, 104]


def test_category_supplement_stops_after_three_candidates(db_session, monkeypatch):
    from prism_ext import category_report, ingest, report_config, subscription

    day = date.today()
    start, end = subscription.report_window("morning", day)
    report_config.set_value(db_session, "category_queries_macro", '["自定义 宏观"]')
    calls = []

    def fake_ingest(keyword, count=10):
        calls.append((keyword, count))
        db_session.add_all([
            _article(500 + index, day, start + timedelta(minutes=index), "macro")
            for index in range(3)
        ])
        db_session.commit()
        return {"result": 3, "new": 3, "dup": 0, "fail": 0}

    monkeypatch.setattr(ingest, "ingest_keyword", fake_ingest)
    articles = category_report._supplement_candidates(db_session, "macro", "morning", day, start, end, 20)

    assert len(articles) == 3
    assert len(calls) == 1
    assert calls[0][0] == f"{day:%Y年%m月%d日} 盘前 自定义 宏观"


def test_category_supplement_stops_on_search_error(db_session, monkeypatch):
    from prism_ext import category_report, ingest, subscription

    day = date.today()
    start, end = subscription.report_window("morning", day)
    calls = []
    monkeypatch.setattr(
        ingest,
        "ingest_keyword",
        lambda keyword, count=10: calls.append(keyword) or {"error": "搜索不可用"},
    )

    articles = category_report._supplement_candidates(db_session, "macro", "morning", day, start, end, 20)

    assert articles == []
    assert len(calls) == 1


def test_generate_category_reports_supplements_missing_category(db_session, monkeypatch):
    from sqlalchemy import select

    from prism_ext import category_report, subscription

    day = date.today()
    start, _ = subscription.report_window("morning", day)
    supplemented = []

    def fake_supplement(db, category, kind, report_day, start, end, limit):
        supplemented.append(category)
        if category != "macro":
            return []
        db.add_all([
            _article(550 + index, report_day, start + timedelta(minutes=index), category)
            for index in range(3)
        ])
        db.commit()
        return category_report._candidate_articles(db, category, start, end, limit)

    monkeypatch.setattr(category_report, "_supplement_candidates", fake_supplement)
    generated = category_report.generate_category_reports(db_session, "morning", day)

    reports = db_session.scalars(select(category_report.FinDayCategoryReport)).all()
    assert supplemented == ["macro", "bank", "ins", "sec"]
    assert generated["generated"] == 1
    assert [row.category_key for row in reports] == ["macro"]


def test_generate_category_reports_requires_three_and_limits_to_five(db_session):
    from sqlalchemy import select

    from prism_ext import category_report, subscription

    day = date.today()
    start, _ = subscription.report_window("morning", day)
    db_session.add_all([
        _article(201, day, start + timedelta(minutes=1), "bank"),
        _article(202, day, start + timedelta(minutes=2), "bank"),
    ])
    db_session.add_all([
        _article(210 + index, day, start + timedelta(minutes=index), "macro")
        for index in range(7)
    ])
    db_session.commit()

    generated = category_report.generate_category_reports(db_session, "morning", day)

    reports = db_session.scalars(select(category_report.FinDayCategoryReport)).all()
    assert generated["generated"] == 1
    assert [row.category_key for row in reports] == ["macro"]
    relations = db_session.scalars(
        select(category_report.FinDayCategoryReportArticle)
        .where(category_report.FinDayCategoryReportArticle.report_id == reports[0].id)
        .order_by(category_report.FinDayCategoryReportArticle.sort_no)
    ).all()
    assert [row.article_id for row in relations] == [216, 215, 214, 213, 212]
    assert [row.sort_no for row in relations] == [1, 2, 3, 4, 5]


def test_generate_category_reports_uses_recency_when_unscored(db_session):
    from sqlalchemy import select

    from prism_ext import category_report, subscription

    day = date.today()
    start, _ = subscription.report_window("morning", day)
    db_session.add_all([
        _article(301 + index, day, start + timedelta(minutes=index), "bank")
        for index in range(5)
    ])
    db_session.commit()

    generated = category_report.generate_category_reports(db_session, "morning", day)

    relations = db_session.scalars(
        select(category_report.FinDayCategoryReportArticle)
        .where(category_report.FinDayCategoryReportArticle.report_id == generated["category_report_ids"][0])
        .order_by(category_report.FinDayCategoryReportArticle.sort_no)
    ).all()
    assert [row.article_id for row in relations] == [305, 304, 303, 302, 301]


def test_category_report_models_only_declare_primary_keys(db_session):
    from sqlalchemy.schema import PrimaryKeyConstraint

    from prism_ext import category_report

    for table in (
        category_report.FinDayCategoryReport.__table__,
        category_report.FinDayCategoryReportArticle.__table__,
    ):
        assert not table.indexes
        assert all(isinstance(constraint, PrimaryKeyConstraint) for constraint in table.constraints)


def test_relation_failure_rolls_back_category_report(db_session, monkeypatch):
    from sqlalchemy import select

    from prism_ext import category_report, subscription

    day = date.today()
    start, _ = subscription.report_window("morning", day)
    db_session.add_all([
        _article(401 + index, day, start + timedelta(minutes=index), "bank")
        for index in range(3)
    ])
    db_session.commit()

    def fail_relation_write(instances):
        raise RuntimeError("模拟关系写入失败")

    monkeypatch.setattr(db_session, "add_all", fail_relation_write)
    with pytest.raises(RuntimeError, match="模拟关系写入失败"):
        category_report.generate_category_reports(db_session, "morning", day)

    assert db_session.scalars(select(category_report.FinDayCategoryReport)).all() == []
    assert db_session.scalars(select(category_report.FinDayCategoryReportArticle)).all() == []


def test_prepare_push_task_uses_category_ids_and_short_code(db_session):
    from prism_ext import subscription

    day = date.today()
    generated = _seed_morning(db_session, day)
    subscription.save_subscription(db_session, "hzy-a", "hzy-a", "gateway-a", ["bank"], ["morning"])

    prepared = subscription.prepare_slot_tasks(db_session, "morning", day)
    assert prepared["prepared"] == 1
    assert subscription.prepare_slot_tasks(db_session, "morning", day)["prepared"] == 0

    task = subscription.get_task(db_session, 1, "hzy-a")
    assert task is not None
    assert task["category_report_ids"] == generated["category_report_ids"][1:]
    assert task["title"] == f"财经日报·早报（{day.month}月{day.day}日）"
    assert task["short_code"]
    assert task["url"].endswith(f"/#/report/{task['short_code']}")
    assert task["status"] == "pending"
    assert "payload" not in task
    assert subscription.get_task(db_session, 1, "user-b") is None
    assert subscription.get_task_by_code(db_session, task["short_code"]).user_id == "hzy-a"

    cancelled = subscription.cancel_subscription(
        db_session,
        "hzy-a",
        external_user_id="hzy-a",
        gateway_user_id="gateway-a",
    )
    assert cancelled is not None and cancelled["enabled"] is False
    assert subscription.get_task(db_session, 1, "hzy-a")["status"] == "cancelled"


def test_subscription_save_keeps_uuid_instead_of_platform_subject(db_session):
    from sqlalchemy import func, select

    from prism_ext import subscription

    db_session.add(subscription.FinSubscription(user_id="old-gateway", categories="macro", kinds="morning", enabled=1))
    db_session.commit()

    saved = subscription.save_subscription(db_session, "old-gateway", "hzy-a", "old-gateway", ["bank"], ["morning"])

    assert saved["user_id"] == "old-gateway"
    assert "gateway_user_id" not in saved and "external_user_id" not in saved
    assert db_session.scalar(select(func.count()).select_from(subscription.FinSubscription)) == 1


def test_local_admin_subscription_uses_gateway_as_business_id(db_session):
    from prism_ext import subscription

    saved = subscription.save_subscription(db_session, "local-a", "", "local-a", ["bank"], ["morning"])

    assert saved["user_id"] == "local-a"
    assert "gateway_user_id" not in saved and "external_user_id" not in saved


def test_subscribed_home_and_content_filter_categories(db_session):
    from prism_ext import subscription

    day = date.today()
    now = datetime.combine(day, datetime.strptime("08:00", "%H:%M").time())
    _seed_morning(db_session, day)
    subscription.save_subscription(db_session, "hzy-a", "hzy-a", "gateway-a", ["bank"], ["morning"])

    cards = subscription.today_reports(db_session, "hzy-a", now, external_user_id="hzy-a", gateway_user_id="gateway-a")
    assert len(cards["items"]) == 1
    card = cards["items"][0]
    assert card["source"] == "subscription"
    assert card["display_status"] == "updated"
    assert card["headline"] == "文章101"
    assert len(card["category_report_ids"]) == 1

    content = subscription.report_content(
        db_session,
        "hzy-a",
        "morning",
        day,
        now,
        external_user_id="hzy-a",
        gateway_user_id="gateway-a",
    )
    assert content["source"] == "subscription"
    assert [section["category_key"] for section in content["report"]["sections"]] == ["bank"]
    with pytest.raises(LookupError):
        subscription.report_content(
            db_session,
            "hzy-a",
            "noon",
            day,
            now,
            external_user_id="hzy-a",
            gateway_user_id="gateway-a",
        )


def test_unsubscribed_home_reads_all_public_categories(db_session):
    from prism_ext import subscription

    day = date.today()
    now = datetime.combine(day, datetime.strptime("08:00", "%H:%M").time())
    generated = _seed_morning(db_session, day)

    cards = subscription.today_reports(db_session, "user-c", now)
    assert len(cards["items"]) == 3
    card = cards["items"][0]
    assert card["source"] == "category_report"
    assert card["display_status"] == "updated"
    assert card["headline"] == "文章102"
    assert card["category_report_ids"] == generated["category_report_ids"]

    content = subscription.report_content(db_session, "user-c", "morning", day, now)
    assert content["source"] == "category_report"
    assert [section["category_key"] for section in content["report"]["sections"]] == ["macro", "bank"]


def test_latest_category_report_falls_back_to_previous_day(db_session):
    from prism_ext import category_report, subscription

    today = date.today()
    yesterday = today - timedelta(days=1)
    _seed_morning(db_session, yesterday)
    now = datetime.combine(today, datetime.strptime("08:00", "%H:%M").time())

    reports = category_report.latest_reports(db_session, "morning", today, ["bank"])
    assert reports and reports[0].report_date == yesterday

    cards = subscription.today_reports(db_session, "user-c", now)
    card = cards["items"][0]
    assert card["cached"] is True
    assert card["display_status"] == "pending"
    assert card["content_report_date"] == f"{yesterday:%Y-%m-%d}"
