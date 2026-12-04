"""文章质量分：DeepSeek 批量评分。

无本地 embedding/小模型可用（已核实 .venv 无 torch/sentence-transformers/fastembed，
配置中只有注释掉的 Ollama 示例），按既定决策采用 L3：LLM 批量打分。

评分不阻塞任何流水线：调用失败或输出非法时该批保持未评分（quality_score=NULL），
选稿按原逻辑兜底。只有未评分的文章会被送评，避免重复消耗 token。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_SCORE_SYSTEM = """你是财经资讯主编。为每篇候选文章打质量分（0-100 的整数），只输出 JSON。

评分维度：新闻价值与信息量、时效性、信源可信度、标题与摘要的信息密度。
参考标准：
90-100 重磅政策/权威发布/重大市场事件
70-89  有价值的市场资讯或深度分析
50-69  常规资讯、增量信息有限
<50    标题党、低信息密度、疑似营销或旧闻翻新

只使用给定的候选 id，不得遗漏、不得重复、不得编造。
输出格式（不要输出任何其他内容）：
{"scores":[{"id":<候选id>,"score":<0-100整数>,"reason":"<不超过30字的一句话理由>"}]}"""


def score_candidates(candidates: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """对一批候选文章评分，返回 {id: {"score": int, "reason": str}}。

    只返回通过校验的条目；整体失败返回空字典，调用方按未评分处理。
    """
    if not candidates:
        return {}
    api_key = os.getenv("DEEPSEEK_API_KEY") or ""
    if not api_key:
        logger.warning("DEEPSEEK_API_KEY 未配置，跳过质量评分")
        return {}
    api_url = os.getenv("DEEPSEEK_API_URL") or "https://api.deepseek.com/v1/chat/completions"
    model = os.getenv("DEEPSEEK_MODEL") or "deepseek-chat"

    brief = [
        {
            "id": c["id"],
            "title": (c.get("title") or "")[:120],
            "summary": (c.get("summary") or "")[:200],
            "source": (c.get("source") or "")[:32],
            "publish_time": (c.get("publish_time") or "")[:16],
        }
        for c in candidates
    ]
    user_prompt = f"共 {len(brief)} 篇候选：\n" + json.dumps(brief, ensure_ascii=False)

    try:
        with httpx.Client(timeout=120) as client:
            resp = client.post(
                api_url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": _SCORE_SYSTEM},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.3,
                    "max_tokens": 4096,
                },
            )
            resp.raise_for_status()
            text = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
    except Exception as e:  # noqa: BLE001 - 评分失败降级为未评分
        logger.error("质量评分调用失败: %s", e)
        return {}

    from prism_ext.ingest import _parse_rewrite_json

    payload = _parse_rewrite_json(text)
    raw_scores = payload.get("scores") if isinstance(payload, dict) else None
    if not isinstance(raw_scores, list):
        logger.warning("质量评分输出非法: %s", (text or "")[:200])
        return {}

    valid_ids = {c["id"] for c in candidates}
    scores: dict[int, dict[str, Any]] = {}
    for entry in raw_scores:
        if not isinstance(entry, dict):
            continue
        article_id = entry.get("id")
        score = entry.get("score")
        if (
            isinstance(article_id, bool)
            or not isinstance(article_id, int)
            or article_id not in valid_ids
            or article_id in scores
            or isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not 0 <= score <= 100
        ):
            logger.warning("质量评分条目校验失败，丢弃: %s", entry)
            continue
        reason = entry.get("reason")
        scores[article_id] = {
            "score": int(round(score)),
            "reason": (reason if isinstance(reason, str) else "")[:255],
        }
    return scores


def ensure_scored(db, articles: list[Any], batch_size: int | None = None) -> dict[int, dict[str, Any]]:
    """给未评分的文章批量补评分并落库（每篇一次提交，单批失败不影响其他批）。

    返回本次新评出的 {id: {"score": int, "reason": str}}；任何异常都向外抛出，
    由调用方决定降级策略（选稿不接受评分失败而中断）。
    """
    unscored = [a for a in articles if getattr(a, "quality_score", None) is None]
    if not unscored:
        return {}
    if batch_size is None:
        batch_size = int(os.getenv("QUALITY_SCORE_BATCH") or "15")
    batch_size = max(1, min(batch_size, 30))
    new_scores: dict[int, dict[str, Any]] = {}
    for offset in range(0, len(unscored), batch_size):
        batch = unscored[offset : offset + batch_size]
        candidates = [
            {
                "id": a.id,
                "title": a.title,
                "summary": a.summary or a.snippet or "",
                "source": a.site_name,
                "publish_time": a.publish_time.strftime("%Y-%m-%d %H:%M") if a.publish_time else "",
            }
            for a in batch
        ]
        scores = score_candidates(candidates)
        for article in batch:
            result = scores.get(article.id)
            if result is None:
                continue
            article.quality_score = result["score"]
            article.quality_reason = result["reason"]
            db.add(article)
            new_scores[article.id] = result
        db.commit()
    return new_scores
