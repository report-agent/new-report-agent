"""Offline reconciliation of interrupted template orders; no timeout-based refunds."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from sqlalchemy import select

from prism_ext import credits


def recover_orders(session_factory, directory: Path, *, apply: bool = False, workers_stopped: bool = False, refund_missing: bool = False, user_id: str | None = None) -> list[dict]:
    """Workers must stay stopped throughout apply, including remote/shared-DB workers.

    Manifests are application-owned evidence written only after screenshot/upload
    success. Ambiguous/corrupt evidence is never converted into an automatic refund.
    The caller backs up the ledger before applying; no schema initialization is run.
    """
    if apply and not workers_stopped:
        raise ValueError("执行恢复前必须停止所有生成进程并确认 workers_stopped")
    if not directory.is_dir():
        raise ValueError("分享产物目录不存在，不能据此判断产物缺失")
    user_id = user_id or credits._current_user()
    with session_factory() as db:
        pending = db.execute(select(credits.TemplateOrder.id, credits.TemplateOrder.fingerprint).where(credits.TemplateOrder.user_id == user_id, credits.TemplateOrder.status == "pending")).all()
    evidence: dict[str, list[dict]] = {}
    corrupt = False
    for path in directory.glob("*.json"):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            report = item["report"]
            if not isinstance(report, dict):
                raise ValueError("Invalid report")
            key = report.get("request_id")
            if key:
                evidence.setdefault(str(key), []).append(item)
        except (OSError, ValueError, KeyError, TypeError):
            corrupt = True
    output = []
    for order_id, fingerprint in pending:
        matches = evidence.get(order_id, [])
        result = None
        action = "review"
        reason = "没有可核验的生成结果；需核对产物、备份与 OBS 后再决定"
        if len(matches) == 1:
            item = matches[0]
            calculated = hashlib.sha256(json.dumps(item["report"], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            candidate = item.get("result")
            if isinstance(candidate, dict):
                share_id = candidate.get("share_id")
                safe_id = isinstance(share_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", share_id)
                files_present = safe_id and all((directory / f"{share_id}.{suffix}").is_file() for suffix in ("html", "png"))
                if calculated == fingerprint and files_present and candidate.get("share_url") and candidate.get("image_url"):
                    result, action, reason = candidate, "complete", "请求指纹、结果清单与 HTML/PNG 一致"
                else:
                    reason = "结果指纹或产物不完整，保留待人工核对"
        elif len(matches) > 1:
            reason = "同一请求存在多份产物，保留待人工核对"
        elif refund_missing and not corrupt:
            action, reason = "refund", "负责人已核对缺失产物并显式选择退款"
        if apply and action != "review":
            credits.complete_template(order_id, result, session_factory=session_factory, user_id=user_id)
        output.append({"order_id": order_id, "action": action, "applied": apply and action != "review", "reason": reason})
    return output
