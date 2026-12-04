"""Source labels and notices shared by retrieval, reports and public shares."""

from __future__ import annotations

import json

WEB_NOTICE = "相关信息来源于互联网公开资料，未经独立核实，仅供参考，不构成投资建议，请以原始来源及官方发布为准。"
UNKNOWN_NOTICE = "部分信息的采集来源尚未确认，请核对原始来源及官方发布，仅供参考，不构成投资建议。"


def source_type(value: object) -> str:
    return value if isinstance(value, str) and value in ("mcp", "web") else "unknown"


def source_label(value: object) -> str:
    return {"mcp": "内部数据源", "web": "来源于互联网", "unknown": "来源未确认"}[source_type(value)]


def source_types(report: dict) -> list[str]:
    return list(dict.fromkeys(source_type(item.get("source_type")) for section in report.get("sections", []) for item in section.get("items", [])))


def source_notice(kinds: list[str]) -> str:
    parts = []
    if "web" in kinds:
        parts.append(WEB_NOTICE)
    if "unknown" in kinds:
        parts.append(UNKNOWN_NOTICE)
    return "\n".join(parts)


def bind_tool_sources(report: dict, runtime) -> None:
    """Only actual web_search ToolMessages can certify a conversational draft."""
    state = getattr(runtime, "state", None) or {}
    sources = {}
    for message in state.get("messages", []):
        get = message.get if isinstance(message, dict) else lambda key, default=None: getattr(message, key, default)
        if get("type") != "tool" or get("name") != "web_search":
            continue
        try:
            data = json.loads(get("content", ""))
        except (ValueError, TypeError):
            continue
        for item in data.get("results", []) if isinstance(data, dict) else []:
            if isinstance(item, dict) and isinstance(item.get("url"), str):
                sources[item["url"]] = source_type(item.get("source_type"))
    for section in report.get("sections", []):
        for item in section.get("items", []):
            item["source_type"] = sources.get(item.get("url"), "unknown")
