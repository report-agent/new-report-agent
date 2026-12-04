"""质量评分回归：DeepSeek 调用全部 mock，验证评分落库、选稿接入与失败降级。"""

import json
from datetime import date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from prism_ext import business_db, category_report, quality
from prism_ext.ingest import FinArticle

DAY = date(2026, 11, 6)


@pytest.fixture
def db_session(tmp_path, monkeypatch):
    for module_name in ("prism_ext.daily_report", "prism_ext.ingest", "prism_ext.subscription", "prism_ext.category_report", "prism_ext.quality", "prism_ext.report_config"):
        __import__(module_name)
    monkeypatch.setenv("BUSINESS_DB_BACKEND", "sqlite")
    monkeypatch.setenv("BUSINESS_DB_URL", f"sqlite:///{(tmp_path / 'quality.db').as_posix()}")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setattr(business_db, "_database", None)
    engine = create_engine(f"sqlite:///{(tmp_path / 'quality.db').as_posix()}")
    business_db.Base.metadata.create_all(engine)
    from prism_ext.report_config import seed_defaults

    seed_defaults(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _article(article_id, day, publish_at, category="bank"):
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
        fetch_date=day,
        rewritten=0,
        article_type=1,
        category=category,
        is_deleted=0,
    )


def _seed_morning(db, day):
    from prism_ext import subscription

    start, _ = subscription.report_window("morning", day)
    for index, category in enumerate(("macro", "bank", "ins", "sec")):
        for offset in range(3):
            article_id = index * 10 + offset + 1
            db.add(_article(article_id, day, start + timedelta(minutes=article_id), category))
    db.commit()


def _mock_deepseek(monkeypatch, handler):
    original = httpx.Client

    def factory(**kwargs):
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(quality.httpx, "Client", factory)


def _batch_candidates(request) -> list[dict]:
    payload = json.loads(request.content.decode())
    return json.loads(payload["messages"][1]["content"].split("\n", 1)[1])


def _score_payload(scores: dict[int, int]):
    return {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {"scores": [{"id": i, "score": s, "reason": "理由"} for i, s in scores.items()]},
                        ensure_ascii=False,
                    )
                }
            }
        ]
    }


def test_scoring_persists_and_selection_receives_scores(db_session, monkeypatch):
    _seed_morning(db_session, DAY)
    seen_batches = []

    def handler(request):
        seen_batches.append(_batch_candidates(request))
        return httpx.Response(
            200,
            json=_score_payload({c["id"]: 60 + c["id"] % 40 for c in seen_batches[-1]}),
        )

    _mock_deepseek(monkeypatch, handler)
    captured = {}
    original_select = category_report._select_articles

    def spy_select(category, articles, scores=None):
        captured[category] = scores
        return original_select(category, articles, scores)

    monkeypatch.setattr(category_report, "_select_articles", spy_select)

    result = category_report.generate_category_reports(db_session, "morning", DAY)
    assert result["generated"] == 4
    assert seen_batches, "质量评分没有被调用"
    all_articles = db_session.query(FinArticle).all()
    scored_ids = set()
    for candidates in seen_batches:
        scored_ids.update(c["id"] for c in candidates)
        assert 1 <= len(candidates) <= 15
    assert scored_ids == {a.id for a in all_articles}
    # 分数与理由已落库
    for row in all_articles:
        assert row.quality_score is not None
        assert 0 <= row.quality_score <= 100
        assert row.quality_reason == "理由"
    # 选稿收到了质量分映射
    assert len(captured) == 4
    for scores in captured.values():
        assert scores and all(value is not None for value in scores.values())


def test_selection_falls_back_when_scoring_fails(db_session, monkeypatch):
    _seed_morning(db_session, DAY)

    def handler(request):
        return httpx.Response(500, json={"error": "upstream"})

    _mock_deepseek(monkeypatch, handler)

    result = category_report.generate_category_reports(db_session, "morning", DAY)
    assert result["generated"] == 4
    assert all(row.quality_score is None for row in db_session.query(FinArticle).all())


def test_malformed_scores_are_dropped(db_session, monkeypatch):
    _seed_morning(db_session, DAY)

    def handler(request):
        content = json.dumps(
            {
                "scores": [
                    {"id": 1, "score": 88, "reason": "好"},
                    {"id": 2, "score": 120, "reason": "越界丢弃"},
                    {"id": 999, "score": 50, "reason": "不在候选丢弃"},
                    {"id": 3, "score": "bad"},
                    "garbage",
                ]
            },
            ensure_ascii=False,
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    _mock_deepseek(monkeypatch, handler)

    result = category_report.generate_category_reports(db_session, "morning", DAY)
    assert result["generated"] == 4
    scores = {row.id: row.quality_score for row in db_session.query(FinArticle).all()}
    assert scores[1] == 88
    assert scores[2] is None
    assert scores[3] is None
    assert 999 not in scores


def test_scored_articles_are_not_rescored(db_session, monkeypatch):
    _seed_morning(db_session, DAY)
    db_session.query(FinArticle).filter(FinArticle.id == 1).update({"quality_score": 77})
    db_session.commit()
    batches = []

    def handler(request):
        candidates = _batch_candidates(request)
        batches.append(candidates)
        return httpx.Response(200, json=_score_payload({c["id"]: 50 for c in candidates}))

    _mock_deepseek(monkeypatch, handler)

    category_report.generate_category_reports(db_session, "morning", DAY)
    assert batches, "首次应有评分调用"
    sent_ids = {c["id"] for batch in batches for c in batch}
    assert 1 not in sent_ids, "已评分的文章不应重复送评"
    assert db_session.get(FinArticle, 1).quality_score == 77


def test_score_candidates_without_key_returns_empty(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    assert quality.score_candidates([{"id": 1, "title": "t"}]) == {}


def test_scoring_disabled_by_config(db_session, monkeypatch):
    """fin_report_config 关闭质量评分后：零 DeepSeek 调用，选稿照常。"""
    from prism_ext import report_config

    _seed_morning(db_session, DAY)
    report_config.set_value(db_session, "quality_scoring_enabled", "false")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=_score_payload({}))

    _mock_deepseek(monkeypatch, handler)

    result = category_report.generate_category_reports(db_session, "morning", DAY)
    assert result["generated"] == 4
    assert calls == [], "评分已关闭，不应调用 DeepSeek"
    assert all(row.quality_score is None for row in db_session.query(FinArticle).all())


def test_batch_size_comes_from_config(db_session, monkeypatch):
    """fin_report_config 的 quality_score_batch 控制每批送评篇数。"""
    from prism_ext import report_config

    _seed_morning(db_session, DAY)
    report_config.set_value(db_session, "quality_score_batch", "2")
    batches = []

    def handler(request):
        candidates = _batch_candidates(request)
        batches.append(candidates)
        return httpx.Response(200, json=_score_payload({c["id"]: 60 for c in candidates}))

    _mock_deepseek(monkeypatch, handler)

    category_report.generate_category_reports(db_session, "morning", DAY)
    assert batches and all(len(batch) <= 2 for batch in batches)


def test_report_config_does_not_fallback_when_rows_are_missing(db_session):
    from prism_ext import report_config

    db_session.query(report_config.FinReportConfig).delete()
    db_session.commit()
    assert report_config.all_config(db_session) == {}
    assert report_config.get_value(db_session, "quality_scoring_enabled") == ""


def test_report_config_helpers(db_session):
    from prism_ext import report_config

    # 默认值
    assert report_config.get_bool(db_session, "quality_scoring_enabled") is True
    assert report_config.get_int(db_session, "quality_score_batch", default=15, lo=1, hi=30) == 15
    assert report_config.get_list(db_session, "report_queries_morning") == report_config.REPORT_QUERIES["morning"]
    assert report_config.get_list(db_session, "category_queries_bank") == report_config.CATEGORY_QUERIES["bank"]
    # 表内覆盖
    report_config.set_value(db_session, "quality_scoring_enabled", "false")
    assert report_config.get_bool(db_session, "quality_scoring_enabled") is False
    report_config.set_value(db_session, "report_queries_morning", '["自定义 早间","自定义 早间"]')
    assert report_config.get_list(db_session, "report_queries_morning") == ["自定义 早间"]
    # 非法值回落默认
    report_config.set_value(db_session, "quality_score_batch", "abc")
    assert report_config.get_int(db_session, "quality_score_batch", default=15, lo=1, hi=30) == 15
    report_config.set_value(db_session, "quality_score_batch", "99")
    assert report_config.get_int(db_session, "quality_score_batch", default=15, lo=1, hi=30) == 30
    # all_config = 默认 + 覆盖
    merged = report_config.all_config(db_session)
    assert merged["quality_scoring_enabled"] == "false"
    assert merged["quality_score_batch"] == "99"


def test_report_config_routes_validate_and_persist_values(db_session, monkeypatch):
    from fastapi import HTTPException

    from prism_ext import server

    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(server.ingest_mod, "_get_session", factory)
    monkeypatch.setattr(server.subscription_mod, "current_user", lambda: ("user", "external", "gateway"))

    assert server.reports_config()["data"] == server.report_config_mod.DEFAULTS
    updated = server.reports_config_set(
        server.ReportConfigSetRequest(key="quality_scoring_enabled", value=" YES ")
    )
    assert updated["data"]["quality_scoring_enabled"] == "true"
    updated = server.reports_config_set(
        server.ReportConfigSetRequest(key="quality_score_batch", value=" 7 ")
    )
    assert updated["data"]["quality_score_batch"] == "7"
    assert server.reports_config()["data"]["quality_score_batch"] == "7"
    updated = server.reports_config_set(
        server.ReportConfigSetRequest(key="report_queries_noon", value='[" A股 午评 ","A股 午评","午间 政策"]')
    )
    assert json.loads(updated["data"]["report_queries_noon"]) == ["A股 午评", "午间 政策"]

    invalid_values = (
        ("unknown", "true"),
        ("quality_scoring_enabled", "maybe"),
        ("quality_score_batch", "0"),
        ("quality_score_batch", "31"),
        ("quality_score_batch", "abc"),
        ("report_queries_morning", "not-json"),
        ("report_queries_morning", "[]"),
        ("report_queries_morning", '["valid", 1]'),
        ("category_queries_bank", '["   "]'),
    )
    for key, value in invalid_values:
        with pytest.raises(HTTPException) as exc_info:
            server.reports_config_set(server.ReportConfigSetRequest(key=key, value=value))
        assert exc_info.value.status_code == 400


def test_report_config_routes_require_login(monkeypatch):
    from fastapi import HTTPException

    from prism_ext import server

    def deny():
        raise PermissionError("请先登录")

    monkeypatch.setattr(server.subscription_mod, "current_user", deny)
    with pytest.raises(HTTPException) as exc_info:
        server.reports_config()
    assert exc_info.value.status_code == 401
    with pytest.raises(HTTPException) as exc_info:
        server.reports_config_set(
            server.ReportConfigSetRequest(key="quality_scoring_enabled", value="false")
        )
    assert exc_info.value.status_code == 401


def test_selection_prioritizes_quality_then_recency():
    start = datetime(2026, 11, 6, 8, 0)
    articles = [_article(index, DAY, start + timedelta(minutes=index)) for index in range(1, 7)]
    scores = {1: 70, 2: 95, 3: 80, 4: 95, 5: 60, 6: None}

    selected = category_report._select_articles("bank", articles, scores)

    assert [article.id for article in selected] == [4, 2, 3, 1, 5]


def test_selection_without_scores_uses_recency():
    start = datetime(2026, 11, 6, 8, 0)
    articles = [_article(index, DAY, start + timedelta(minutes=index)) for index in range(1, 7)]

    selected = category_report._select_articles("bank", articles, {})

    assert [article.id for article in selected] == [6, 5, 4, 3, 2]


def test_report_window_requests_and_preserves_content(db_session, monkeypatch):
    from prism_ext import daily_report

    monkeypatch.setattr(daily_report, "_get_session", sessionmaker(bind=db_session.get_bind()))
    calls = []

    def search(query, **kwargs):
        calls.append(kwargs)
        return {
            "Result": {
                "WebResults": [
                    {
                        "Title": "有正文的文章",
                        "Url": "https://example.com/with-content",
                        "Summary": "摘要",
                        "Content": "完整正文",
                        "PublishTime": "2026-11-06 07:00:00",
                    }
                ]
            }
        }

    monkeypatch.setattr(daily_report, "prism_search", search)
    items = daily_report._collect_window_items("morning", DAY)
    assert calls and all(call["need_content"] is True for call in calls)
    assert items[0]["content"] == "完整正文"


def test_window_ingest_rejects_missing_content(db_session, monkeypatch):
    from prism_ext import daily_report

    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(daily_report, "_get_session", factory)
    items = [
        {
            "title": "有正文",
            "summary": "摘要",
            "content": "正文",
            "url": "https://example.com/content-ok",
            "publish_time": "2026-11-06 09:00",
        },
        {
            "title": "无正文",
            "summary": "摘要",
            "content": "",
            "url": "https://example.com/content-empty",
            "publish_time": "2026-11-06 09:01",
        },
    ]

    stats = daily_report._ingest_window_items(items, "noon", DAY)

    assert stats == {"new": 1, "dup": 0, "fail": 1}
    rows = db_session.query(FinArticle).all()
    assert len(rows) == 1 and rows[0].content == "正文"


def test_full_ingest_rejects_empty_final_content(db_session, monkeypatch):
    from prism_ext import ingest

    factory = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(ingest, "_get_session", factory)
    monkeypatch.setenv("REWRITE_ENABLED", "false")
    monkeypatch.setattr(
        ingest,
        "prism_search",
        lambda *args, **kwargs: {
            "Result": {
                "WebResults": [
                    {"Title": "有正文", "Url": "https://example.com/full-ok", "Content": "正文"},
                    {"Title": "无正文", "Url": "https://example.com/full-empty", "Content": ""},
                ]
            }
        },
    )

    stats = ingest.ingest_keyword("测试")

    assert stats["new"] == 1 and stats["fail"] == 1
    rows = db_session.query(FinArticle).all()
    assert len(rows) == 1 and rows[0].content == "正文"
