"""Prism finance API contract: fake HTTP only, no search/LLM/production storage."""

from datetime import date, datetime
from types import SimpleNamespace

import httpx
import pytest

from prism_ext import daily_report as pipeline, ingest, tools


@pytest.fixture
def search_http(monkeypatch):
    monkeypatch.setenv("PRISM_SEARCH_BASE_URL", "https://search.example")
    monkeypatch.setenv("PRISM_SEARCH_TOKEN", "fake-prism-key")
    monkeypatch.setattr(tools, "_circuit_until", 0)
    requests = []
    results = []
    original = httpx.Client

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "ResponseMetadata": {"RequestId": "fake"},
                "Result": {"WebResults": results},
            },
        )

    monkeypatch.setattr(
        tools.httpx,
        "Client",
        lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs),
    )
    return requests, results


def test_finance_request_uses_documented_route_and_summary_mode(search_http):
    import json

    requests, _ = search_http
    assert "error" not in tools.prism_search(
        "  market news  ",
        count=3,
        need_content=False,
        time_range="OneDay",
        sort_by="time",
    )
    assert len(requests) == 1
    request = requests[0]
    body = json.loads(request.content)
    assert body["Query"] == "market news"
    assert body["intent"] == body["data_domain"] == "finance"
    assert body["Filter"]["NeedContent"] is False
    assert body["Filter"]["NeedUrl"] is True
    assert body["NeedSummary"] is False
    assert body["TimeRange"] == "OneDay"
    assert body["sort_by"] == "time" and body["Count"] == 10
    assert request.headers["authorization"] == "Bearer fake-prism-key"
    assert len(request.headers["x-trace-id"]) == 32
    assert request.headers["user-agent"] == "financial-daily-agent/1.0"
    assert not request.url.query
    # Empty success stays empty: the caller never sends a second fallback request.
    assert tools.search_circuit_open() is False


@pytest.mark.parametrize(
    "kwargs", [{"time_range": "OneHour"}, {"sort_by": "score"}, {"count": "bad"}]
)
def test_invalid_options_do_not_call_search(search_http, kwargs):
    requests, _ = search_http
    assert tools.prism_search("market", **kwargs)["error_kind"] == "configuration"
    assert requests == []


def test_full_text_mode_remains_available(search_http):
    import json

    requests, _ = search_http
    tools.prism_search("market", count=100, need_content=True)
    body = json.loads(requests[0].content)
    assert body["Count"] == 50 and body["Filter"]["NeedContent"] is True
    assert body["TimeRange"] == ""


def test_tool_preserves_source_types_without_guessing_from_authority(
    search_http, monkeypatch
):
    import json
    import deerflow.config

    requests, results = search_http
    results.extend(
        [
            {
                "Title": "Purchased",
                "SourceType": "mcp",
                "Summary": "Supplier summary",
                "Url": "https://news.test/1",
            },
            {
                "Title": "Web",
                "SourceType": "web",
                "Summary": "Web summary",
                "Url": "https://news.test/2",
            },
            {
                "Title": "Legacy",
                "Id": "gildata_legacy",
                "AuthInfoLevel": 1,
                "Summary": "Legacy summary",
                "Url": "https://news.test/3",
            },
        ]
    )
    monkeypatch.setattr(
        deerflow.config,
        "get_app_config",
        lambda: SimpleNamespace(get_tool_config=lambda _: None),
    )
    output = json.loads(tools.web_search_tool.func("market", time_range="OneWeek"))
    assert [r["source_type"] for r in output["results"]] == ["mcp", "web", "unknown"]
    assert [r["content"] for r in output["results"]] == [
        "Supplier summary",
        "Web summary",
        "Legacy summary",
    ]
    assert json.loads(requests[0].content)["Filter"]["NeedContent"] is True
    assert len(requests) == 1


@pytest.mark.parametrize(
    "kind,expected", [("morning", "OneWeek"), ("noon", "OneDay"), ("evening", "OneDay")]
)
def test_report_window_keeps_overnight_news_and_fetches_bodies(
    monkeypatch, kind, expected
):
    day = date(2026, 11, 6)
    calls = []

    def search(query, **options):
        calls.append((query, options))
        return {
            "Result": {
                "WebResults": [
                    {
                        "Title": "News",
                        "Url": "https://news.test/1",
                        "SourceType": "mcp",
                        "Summary": "Summary",
                        "Content": "Body",
                        "PublishTime": datetime.combine(
                            day, pipeline._hm(kind, "window_end")
                        ).isoformat(),
                    }
                ]
            }
        }

    monkeypatch.setattr(pipeline, "prism_search", search)
    items = pipeline._collect_window_items(kind, day, queries=["测试关键词"])
    assert len(calls) == 1
    assert all(
        opts
        == {
            "count": 10,
            "query_rewrite": False,
            "need_content": True,
            "time_range": expected,
            "sort_by": "time",
        }
        for _, opts in calls
    )
    assert items[0]["source_type"] == "mcp"
    assert items[0]["content"] == "Body"


def test_ingestion_requests_article_bodies(monkeypatch):
    calls = []
    monkeypatch.setattr(
        ingest,
        "prism_search",
        lambda *a, **kw: calls.append(kw) or {"error": "mock stops before storage"},
    )
    assert ingest.ingest_keyword("market")["error"] == "mock stops before storage"
    assert calls == [{"count": 10, "need_content": True}]
