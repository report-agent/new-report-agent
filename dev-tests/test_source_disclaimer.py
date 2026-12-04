"""Source notices and migrations: isolated storage, no paid/live calls."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, text

from prism_ext import provenance, share
from prism_ext.share_layouts import render_layout


def report(kind):
    return {
        "title": "Source check",
        "sections": [
            {
                "category": "News",
                "items": [
                    {
                        "title": "News",
                        "summary": "Summary",
                        "url": "https://news.test/1",
                        "source_type": kind,
                    }
                ],
            }
        ],
    }


@pytest.mark.parametrize("template", list(share.SHARE_TEMPLATES))
def test_every_layout_marks_web_and_contains_disclaimer(template):
    page = render_layout(report("web"), template, "https://share.test/one")
    assert 'data-source-type="web"' in page
    assert provenance.WEB_NOTICE in page
    assert provenance.source_label("web") in page


def test_purchased_only_report_has_no_web_notice():
    page = render_layout(report("mcp"), "classic", "https://share.test/one")
    assert provenance.WEB_NOTICE not in page
    assert provenance.UNKNOWN_NOTICE not in page
    assert 'data-source-type="mcp"' in page


def test_legacy_is_unknown_not_purchased_or_web():
    page = render_layout(report(None), "classic", "https://share.test/one")
    assert provenance.UNKNOWN_NOTICE in page
    assert provenance.WEB_NOTICE not in page
    assert 'data-source-type="unknown"' in page


def test_mixed_report_retains_individual_labels():
    mixed = report("mcp")
    mixed["sections"][0]["items"] += report("web")["sections"][0]["items"]
    page = render_layout(mixed, "dark", "https://share.test/one")
    assert 'data-source-type="mcp"' in page and 'data-source-type="web"' in page
    assert page.count(provenance.WEB_NOTICE) == 1


def test_model_cannot_promote_web_to_purchased():
    draft = report("mcp")
    runtime = SimpleNamespace(
        state={
            "messages": [
                {
                    "type": "tool",
                    "name": "web_search",
                    "content": '{"results":[{"url":"https://news.test/1","source_type":"web"}]}',
                }
            ]
        }
    )
    provenance.bind_tool_sources(draft, runtime)
    assert draft["sections"][0]["items"][0]["source_type"] == "web"
    provenance.bind_tool_sources(draft, None)
    assert draft["sections"][0]["items"][0]["source_type"] == "unknown"


def test_article_provenance_migration_is_previewed_and_idempotent():
    path = (
        Path(__file__).resolve().parents[1]
        / "backend/scripts/migrate_article_provenance.py"
    )
    spec = importlib.util.spec_from_file_location("source_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as db:
            db.execute(
                text(
                    "CREATE TABLE fin_article (id INTEGER PRIMARY KEY, title VARCHAR(80))"
                )
            )
            db.execute(text("INSERT INTO fin_article(id,title) VALUES (1,'Original')"))
        assert not module.migrate(engine)["applied"]
        assert "source_type" not in {
            c["name"] for c in inspect(engine).get_columns("fin_article")
        }
        assert module.migrate(engine, apply=True)["applied"]
        assert module.migrate(engine, apply=True)["action"] == "already_present"
        with engine.connect() as db:
            assert db.execute(
                text("SELECT title,source_type FROM fin_article")
            ).one() == ("Original", "unknown")
    finally:
        engine.dispose()


def test_article_source_survives_catalogue_and_server_share_resolution(monkeypatch):
    from datetime import date

    from sqlalchemy.orm import sessionmaker

    from prism_ext import category_report, ingest

    engine = create_engine("sqlite:///:memory:")
    ingest.FinArticle.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with factory() as db:
            article = ingest.FinArticle(
                title="Web article",
                category="macro",
                fetch_date=date.today(),
                source_type="web",
                source_url="https://news.test/1",
                url_hash="a" * 32,
            )
            db.add(article)
            db.commit()
            assert ingest._article_brief(article)["source_type"] == "web"
            assert category_report._article_item(article)["source_type"] == "web"
        monkeypatch.setattr(share, "_get_session", factory)
        resolved = share._report_from_database(
            {
                "sections": [
                    {
                        "category": "News",
                        "items": [{"id": article.id, "source_type": "mcp"}],
                    }
                ]
            }
        )
        assert resolved["sections"][0]["items"][0]["source_type"] == "web"
    finally:
        engine.dispose()


@pytest.mark.parametrize('content, expected', [
    ('# 标题\n\n**重点**\n\n- 一\n- 二\n\n|列|值|\n|-|-|\n|A|B|', ['<h1>标题</h1>', '<strong>重点</strong>', '<table>']),
    ('<h2>HTML标题</h2><p>正文</p><script>alert(1)</script><iframe src="x"></iframe>', ['<h2>HTML标题</h2>', '<p>正文</p>']),
])
def test_article_content_renders_markdown_and_html_safely(content, expected):
    rendered = share._render_article_content(content)
    for fragment in expected:
        assert fragment in rendered
    assert '<script' not in rendered.lower()
    assert '<iframe' not in rendered.lower()
    assert 'alert(1)' not in rendered


def test_article_content_removes_images_and_dangerous_link_protocols():
    rendered = share._render_article_content('[坏链接](javascript:alert(1))\n\n![追踪图](https://tracker.invalid/p.gif)')
    assert 'javascript:' not in rendered.lower()
    assert '<img' not in rendered.lower()


def test_duplicate_urls_in_one_draft_reuse_one_article_id(monkeypatch):
    from sqlalchemy.orm import sessionmaker

    from prism_ext import ingest

    engine = create_engine("sqlite:///:memory:")
    ingest.FinArticle.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(share, "_get_session", factory)
    try:
        draft = {
            "sections": [{
                "category": "News",
                "items": [
                    {"title": "Same", "summary": "One", "url": "https://news.test/same"},
                    {"title": "Same duplicate", "summary": "Two", "url": "https://news.test/same"},
                ],
            }],
        }
        with factory() as db:
            enriched = share.ensure_report_article_ids(draft, db)
            ids = [item["id"] for item in enriched["sections"][0]["items"]]
            assert ids[0] == ids[1]
            assert db.query(ingest.FinArticle).count() == 1
    finally:
        engine.dispose()


def test_share_backfill_preserves_body_and_prefers_full_matching_article():
    from datetime import date, datetime
    from sqlalchemy.orm import sessionmaker
    from prism_ext import ingest

    engine = create_engine("sqlite:///:memory:")
    ingest.FinArticle.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    url = "https://news.test/body"
    try:
        with factory() as db:
            db.add_all([
                ingest.FinArticle(id=1, title="Story", source_url=url, url_hash="1" * 32,
                                  summary="短摘要", content=None, fetch_date=date.today(),
                                  publish_time=datetime.now(), category="macro"),
                ingest.FinArticle(id=2, title="Story", source_url=url, url_hash="2" * 32,
                                  summary="完整摘要", content="# 完整正文\n\n详情", fetch_date=date.today(),
                                  publish_time=datetime.now(), category="macro"),
            ])
            db.commit()
            draft = {"sections": [{"category": "宏观", "items": [{
                "title": "Story", "summary": "短摘要", "url": url,
            }]}]}
            enriched = share.ensure_report_article_ids(draft, db)
            assert enriched["sections"][0]["items"][0]["id"] == 2
            assert db.get(ingest.FinArticle, 1).content is None
    finally:
        engine.dispose()


def test_share_backfill_stores_body_from_report_without_search():
    from datetime import date, datetime
    from sqlalchemy.orm import sessionmaker
    from prism_ext import ingest

    engine = create_engine("sqlite:///:memory:")
    ingest.FinArticle.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with factory() as db:
            draft = {"sections": [{"category": "宏观", "items": [{
                "title": "Story", "summary": "摘要", "content": "正文详情", "url": "https://news.test/new",
                "publish_time": "2026-11-10 09:00:00",
            }]}]}
            enriched = share.ensure_report_article_ids(draft, db)
            article = db.get(ingest.FinArticle, enriched["sections"][0]["items"][0]["id"])
            assert article.content == "正文详情"
            assert article.fetch_date == date.today()
            assert article.publish_time == datetime(2026, 11, 10, 9, 0)
    finally:
        engine.dispose()


def test_ingest_duplicate_url_can_fill_missing_body():
    from datetime import date, datetime
    from prism_ext import ingest

    engine = create_engine("sqlite:///:memory:")
    ingest.FinArticle.__table__.create(engine)
    from sqlalchemy.orm import sessionmaker
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with factory() as db:
            db.add(ingest.FinArticle(
                id=1, title="Story", source_url="https://news.test/merge",
                url_hash="m" * 32, summary="短摘要", content=None,
                fetch_date=date.today(), publish_time=datetime.now(), category="macro",
            ))
            db.commit()
            assert ingest._merge_article_content(
                db, "m" * 32, content="完整正文内容", summary="更完整摘要", source_type="web"
            )
            db.commit()
            article = db.get(ingest.FinArticle, 1)
            assert article.content == "完整正文内容"
            assert article.summary == "更完整摘要"
            assert article.source_type == "web"
            assert not ingest._merge_article_content(db, "m" * 32, content="短")
    finally:
        engine.dispose()


def test_first_share_reports_missing_body_instead_of_publishing_empty_page(monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from prism_ext import ingest

    engine = create_engine("sqlite:///:memory:")
    ingest.FinArticle.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(share, "_get_session", factory)
    try:
        report = {"sections": [{"category": "宏观", "items": [{
            "title": "只有摘要", "summary": "82字摘要", "url": "https://news.test/short",
        }]}]}
        assert share._report_content_gaps(report) == ["只有摘要"]
        report["sections"][0]["items"][0]["content"] = "正文内容"
        assert share._report_content_gaps(report) == []
    finally:
        engine.dispose()


def test_wechat_authorization_accepts_legacy_file_share(monkeypatch):
    from prism_ext import wechat_share

    class _Db:
        def scalar(self, _query):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setenv("WECHAT_APP_ID", "wx-test")
    monkeypatch.setenv("WECHAT_APP_SECRET", "secret")
    monkeypatch.setenv("WECHAT_STATE_SECRET", "state-secret")
    monkeypatch.setenv("WECHAT_OAUTH_CALLBACK_URL", "https://pre.example.com")
    monkeypatch.setattr(wechat_share, "_get_session", lambda: _Db())
    monkeypatch.setattr(wechat_share, "load_file_share_report", lambda share_id: {"share": {"share_id": share_id}})

    url = wechat_share.build_authorization_url("legacy-share")
    assert "redirect_uri=https%3A%2F%2Fpre.example.com%2Fshare%2Flegacy-share" in url
