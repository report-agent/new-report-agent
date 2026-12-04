"""Prism Search 实时搜索工具。

接入内部 prism-search 服务（测试服 / 生产服），为财经日报智能体提供
实时财经资讯检索能力。返回结构对齐 deer-flow 社区搜索工具：
{"query", "total_results", "results": [{title, url, content, ...}]}
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from uuid import uuid4

import httpx
from langchain.tools import tool

from prism_ext.provenance import source_type

logger = logging.getLogger(__name__)

_circuit_until = 0.0
_circuit_lock = threading.Lock()


def _get_base_url() -> str:
    value = os.getenv("PRISM_SEARCH_BASE_URL", "").strip().rstrip("/")
    if not value:
        raise ValueError("缺少 PRISM_SEARCH_BASE_URL，搜索未发起")
    return value


def _get_token() -> str:
    value = os.getenv("PRISM_SEARCH_TOKEN", "").strip()
    if not value:
        raise ValueError("缺少 PRISM_SEARCH_TOKEN，搜索未发起")
    return value


def search_circuit_open() -> bool:
    with _circuit_lock:
        return time.monotonic() < _circuit_until


def prism_search(
    query: str, count: int = 10, query_rewrite: bool = True, *,
    need_content: bool = True, time_range: str = "", sort_by: str = "hybrid",
) -> dict:
    """调用 prism-search /api/search，返回解析后的 dict（出错时返回 error 字段）。"""
    global _circuit_until
    try:
        base_url, token = _get_base_url(), _get_token()
        cooldown = int(os.getenv("PRISM_SEARCH_CIRCUIT_SECONDS", "600"))
        if not 60 <= cooldown <= 86400:
            raise ValueError("PRISM_SEARCH_CIRCUIT_SECONDS 须为 60–86400 秒")
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 512:
            raise ValueError("搜索词须为 1–512 个字符")
        if time_range not in ("", "OneDay", "OneWeek", "OneMonth", "OneYear"):
            raise ValueError("TimeRange 须为空或 OneDay/OneWeek/OneMonth/OneYear")
        if sort_by not in ("hybrid", "time"):
            raise ValueError("sort_by 须为 hybrid/time")
        count = max(10, min(int(count), 50))
    except (ValueError, TypeError, OverflowError) as exc:
        return {"error": str(exc), "error_kind": "configuration"}
    if search_circuit_open():
        return {"error": "搜索服务故障冷却中，本次未请求上游", "error_kind": "circuit_open"}
    payload = {
        "Query": query.strip(),
        "SearchType": "web",
        "Count": count,
        "NeedSummary": False,
        "TimeRange": time_range,
        "Filter": {
            "NeedContent": bool(need_content),
            "NeedUrl": True,
            "Sites": "",
            "BlockHosts": "",
            "AuthInfoLevel": 0,
        },
        "QueryControl": {"QueryRewrite": bool(query_rewrite)},
        "ContentFormats": "text",
        "intent": "finance",
        "data_domain": "finance",
        "sort_by": sort_by,
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "X-Trace-Id": uuid4().hex,
        "User-Agent": "financial-daily-agent/1.0",
    }
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.post(f"{base_url}/api/search", headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or not isinstance(data.get("Result"), dict) or not isinstance(data["Result"].get("WebResults"), list):
                raise ValueError("Invalid Prism response structure")
            kinds = [source_type(item.get("SourceType")) for item in data["Result"]["WebResults"] if isinstance(item, dict)]
            logger.info("Prism search completed trace_id=%s mcp=%d web=%d unknown=%d", headers["X-Trace-Id"], kinds.count("mcp"), kinds.count("web"), kinds.count("unknown"))
            return data
    except Exception as e:  # noqa: BLE001 - 工具需要把错误回传给模型
        status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
        with _circuit_lock:
            _circuit_until = max(_circuit_until, time.monotonic() + cooldown)
        logger.error("Prism search failed type=%s status=%s; circuit opened for %ss", type(e).__name__, status, cooldown)
        return {"error": "搜索服务暂时不可用，本次检索已停止", "error_kind": "service_unavailable", "status_code": status}


@tool("web_search", parse_docstring=True)
def web_search_tool(query: str, max_results: int = 10, time_range: str = "", need_content: bool = True) -> str:
    """Search the web for real-time financial news and information via the internal Prism search engine. Best for Chinese financial news, market updates, banking/funds/securities/macro economy topics.

    Args:
        query: Search keywords in Chinese describing what you want to find. Be specific for better results.
        max_results: Requested result batch size, 10–50. Default is 10.
        time_range: Empty for unrestricted dates, or OneDay/OneWeek/OneMonth/OneYear. OneDay means today's Beijing calendar date, not a rolling 24 hours.
        need_content: True by default so news lists, reports and share drafts retain article bodies. Set False only for an explicitly summary-only query. The service may still return a summary if full text is unavailable.
    """
    from deerflow.config import get_app_config

    config = get_app_config().get_tool_config("web_search")
    if config is not None and "max_results" in config.model_extra:
        max_results = config.model_extra.get("max_results", max_results)
    try:
        max_results = max(10, min(int(max_results), 50))
    except (TypeError, ValueError):
        max_results = 10
    try:
        content_limit = max(1000, min(int(os.getenv("PRISM_SEARCH_CONTENT_MAX_CHARS", "6000")), 12000))
    except (TypeError, ValueError):
        content_limit = 6000

    query = query.strip()[:500]
    data = prism_search(query, count=max_results, need_content=need_content, time_range=time_range)
    if "error" in data:
        return json.dumps({"error": data["error"], "query": query}, ensure_ascii=False)

    web_results = (data.get("Result") or {}).get("WebResults") or []
    normalized = []
    for r in web_results[:max_results]:
        if not isinstance(r, dict):
            continue
        content = r.get("Content") or r.get("Summary") or r.get("Snippet") or ""
        normalized.append(
            {
                "title": r.get("Title", ""),
                "url": r.get("Url", ""),
                "content": content[:content_limit],
                "source": r.get("SiteName", ""),
                "publish_time": r.get("PublishTime", ""),
                "authority": r.get("AuthInfoDes", ""),
                "source_type": source_type(r.get("SourceType")),
            }
        )

    if not normalized:
        return json.dumps({"error": "No results found", "query": query}, ensure_ascii=False)

    output = {
        "query": query,
        "total_results": len(normalized),
        "results": normalized,
    }
    return json.dumps(output, indent=2, ensure_ascii=False)
