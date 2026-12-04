"""财经资讯洗稿入库流水线（参考 C:\\code\\AI\\api 日报系统精简移植）。

流程: Prism 搜索 -> URL 哈希查重 -> 近 N 天标题查重 -> DeepSeek 深度洗稿
     （标题/摘要/正文 JSON 输出，正文保留 Markdown 格式与图片链接，
      图片被篡改时正文降级原文，标题强制清除来源署名）-> 入库 fin_article。

业务数据统一使用配置的 MySQL，连接缺失时明确报错；兼容 ARTICLE_DB_URL，
也支持 BUSINESS_DB_URL 或原洗稿项目的 DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from langchain.tools import tool
from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    select,
)
from sqlalchemy.dialects.mysql import BIGINT as MYSQL_BIGINT
from sqlalchemy.orm import Session

from prism_ext.business_db import LONG_TEXT, database_url
from prism_ext.business_db import Base as _Base
from prism_ext.business_db import get_session as _get_session
from prism_ext.provenance import source_type as normalize_source_type
from prism_ext.tools import prism_search

logger = logging.getLogger(__name__)

def _get_db_url():
    return database_url()


class FinArticle(_Base):
    """财经文章主表，字段对齐参考项目 fin_article 的核心列。"""

    __tablename__ = "fin_article"
    __table_args__ = (Index('ix_fin_article_category_visible_publish', 'category', 'is_deleted', 'publish_time', 'id'),)

    id = Column(
        BigInteger().with_variant(MYSQL_BIGINT(unsigned=True), 'mysql').with_variant(Integer, 'sqlite'),
        primary_key=True, autoincrement=True,
    )
    batch_no = Column(String(32), default="", nullable=False)
    keyword = Column(String(255), default="", nullable=False, comment="入库所用搜索关键词")
    title = Column(String(512), nullable=False)
    site_name = Column(String(255), default="", nullable=False)
    source_type = Column(String(16), default="unknown", server_default="unknown", nullable=False)
    source_url = Column(String(1024), default="", nullable=False)
    url_hash = Column(String(32), default="", nullable=False, unique=True)
    snippet = Column(String(1024), default="", nullable=False)
    summary = Column(Text, nullable=True)
    content = Column(LONG_TEXT, nullable=True, comment="正文 Markdown")
    publish_time = Column(DateTime, default=datetime.now, nullable=False)
    logo_url = Column(String(1024), default="", nullable=False)
    rank_score = Column(String(32), default="0", nullable=False)
    auth_info_des = Column(String(64), default="", nullable=False)
    auth_info_level = Column(Integer, default=0, nullable=False)
    fetch_date = Column(Date, nullable=False)
    rewritten = Column(SmallInteger, default=0, nullable=False, comment="1=洗稿成功 0=原文入库")
    article_type = Column(SmallInteger, default=1, nullable=False, comment="1财经 2AI")
    category = Column(String(32), default="", nullable=False, comment="栏目分类: macro/bank/ins/sec")
    quality_score = Column(SmallInteger, nullable=True, comment="质量分 0-100（LLM 批量评分，NULL=未评）")
    quality_reason = Column(String(255), nullable=True, comment="质量分一句话理由")
    is_deleted = Column(SmallInteger, default=0, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


# 栏目分类规则：按命中关键词数打分，取最高分类；平局按 macro/bank/ins/sec 顺序
CATEGORY_KEYS = ("macro", "bank", "ins", "sec")
CATEGORY_RULES: dict[str, tuple[str, ...]] = {
    "macro": ("宏观", "政策", "央行", "经济", "货币", "财政", "GDP", "CPI", "PMI", "国务院", "发改委", "外贸", "汇率"),
    "bank": ("银行", "利率", "信贷", "存款", "贷款", "LPR", "降准", "农商行", "国有大行"),
    "ins": ("基金", "保险", "资管", "理财", "ETF", "公募", "私募", "养老金", "年金"),
    "sec": ("证券", "券商", "股市", "A股", "港股", "美股", "股票", "IPO", "上市公司", "涨停", "板块"),
}


def _classify_category(*texts: str) -> str:
    """按关键词命中数给文章归类，全部未命中时归入 macro。"""
    joined = " ".join(t for t in texts if t)
    scores = {k: sum(1 for w in words if w in joined) for k, words in CATEGORY_RULES.items()}
    best = max(CATEGORY_KEYS, key=lambda k: scores[k])
    return best if scores[best] > 0 else "macro"


# ---------------------------------------------------------------------------
# 查重
# ---------------------------------------------------------------------------


def _url_hash(url: str) -> str:
    return hashlib.md5(url.encode("utf-8")).hexdigest()


def _is_dup(db: Session, url_hash: str, title: str, title_days: int) -> str | None:
    """返回重复原因（url/title），不重复返回 None。"""
    if db.scalar(select(FinArticle.id).where(FinArticle.url_hash == url_hash).limit(1)):
        return "url"
    if title and title_days > 0:
        since = date.today() - timedelta(days=title_days)
        stmt = (
            select(FinArticle.id)
            .where(FinArticle.title == title[:512], FinArticle.fetch_date >= since)
            .limit(1)
        )
        if db.scalar(stmt):
            return "title"
    return None


def _merge_article_content(
    db: Session,
    url_hash: str,
    *,
    content: str,
    summary: str = "",
    source_type: str = "unknown",
) -> bool:
    """补齐同 URL 的空/短正文，不覆盖已有更完整内容。"""
    body = str(content or "").strip()
    if not body:
        return False
    article = db.scalar(select(FinArticle).where(FinArticle.url_hash == url_hash).limit(1))
    if article is None or len(body) <= len(str(article.content or "").strip()):
        return False
    article.content = body
    if len(str(summary or "").strip()) > len(str(article.summary or "").strip()):
        article.summary = str(summary).strip()
    if (not article.source_type or article.source_type == "unknown") and source_type and source_type != "unknown":
        article.source_type = normalize_source_type(source_type)
    return True


# ---------------------------------------------------------------------------
# DeepSeek 洗稿（移植自参考项目 rewrite_service.py）
# ---------------------------------------------------------------------------

_MD_IMAGE_URL_PATTERN = re.compile(r"!\[[^\]]*\]\(\s*(<[^>]+>|[^\s)]+)")


def _extract_image_urls(markdown: str) -> set[str]:
    return {m.group(1).strip("<>") for m in _MD_IMAGE_URL_PATTERN.finditer(markdown or "")}


def _validate_rewritten_images(original: str, rewritten: str) -> bool:
    """校验改写后正文图片链接完整性：不得新增图片链接，原文图片保留率不得低于一半。"""
    original_urls = _extract_image_urls(original)
    rewritten_urls = _extract_image_urls(rewritten)
    if rewritten_urls - original_urls:
        logger.warning("洗稿正文出现新增图片链接，正文降级为原文")
        return False
    if not original_urls:
        return True
    kept = original_urls & rewritten_urls
    if len(kept) * 2 < len(original_urls):
        logger.warning("洗稿正文图片丢失过多，正文降级为原文")
        return False
    return True


_SOURCE_ALIAS_MAP = {
    "eastmoney": ("东方财富网",),
    "10jqka": ("同花顺财经", "同花顺网"),
    "cls": ("财联社",),
    "36kr": ("36氪",),
    "baidu": ("百度新闻", "百度资讯"),
    "yicai": ("第一财经",),
    "stcn": ("证券时报", "证券时报网"),
    "cnstock": ("上海证券报", "中国证券网"),
    "cs.com": ("中国证券报", "中证网"),
    "jrj": ("金融界",),
    "sina": ("手机新浪网", "新浪股市汇", "新浪财经", "新浪新闻", "新浪网"),
    "qq.com": ("腾讯网", "腾讯财经"),
    "163.com": ("网易财经", "网易新闻", "网易网"),
    "ifeng": ("凤凰网", "凤凰财经"),
    "people": ("人民网",),
    "ithome": ("IT之家",),
}


def _source_aliases(source_name: str) -> list[str]:
    source_name = (source_name or "").strip()
    aliases = {source_name} if source_name else set()
    lowered = source_name.lower()
    for marker, brand_names in _SOURCE_ALIAS_MAP.items():
        if marker in lowered:
            aliases.update(brand_names)
    return sorted((a for a in aliases if a), key=len, reverse=True)


def strip_source_from_title(title: str, source_name: str = "") -> str:
    """删除标题中的网站署名、媒体电头和首尾来源标记。"""
    cleaned = re.sub(r"\s+", " ", (title or "").strip())
    for alias in _source_aliases(source_name):
        escaped = re.escape(alias)
        cleaned = re.sub(
            rf"^[【\[（(]?\s*{escaped}\s*[】\]）)]?\s*"
            rf"(?:\d{{1,2}}月\d{{1,2}}日)?(?:电|讯|消息)?\s*[：:,，\-—–|｜]+\s*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(rf"\s*[\-—–|｜]+\s*{escaped}\s*$", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(escaped, "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"^[【\[（(]?[^】\]）)]{1,20}(?:网|财经|新闻|日报|时报|周刊|电视台)"
        r"[】\]）)]?\s*(?:\d{1,2}月\d{1,2}日)?(?:电|讯|消息)?"
        r"\s*[：:,，\-—–|｜]+\s*",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"^[^，,:：]{1,12}(?:社|网|报|台)(?:\d{1,2}月\d{1,2}日)?(?:电|讯|消息)[，,:：\s]+",
        "",
        cleaned,
    )
    return cleaned.strip(" \t\r\n:：,，_-—–|｜")


def _clean_json_content(text: str) -> str:
    """剥离模型输出可能携带的 markdown 代码围栏。"""
    text = (text or "").strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.DOTALL)
    return m.group(1) if m else text


def _parse_rewrite_json(content_text: str) -> dict:
    """解析模型输出 JSON；对 LaTeX 等非法反斜杠转义做兜底修复后重试。"""
    cleaned = _clean_json_content(content_text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        sanitized = re.sub(r'\\(?![\\"/]|u[0-9a-fA-F]{4})', r"\\\\", cleaned)
        result = json.loads(sanitized)
        if isinstance(result, dict):
            for key, value in result.items():
                if isinstance(value, str):
                    value = re.sub(r"\\n(?![a-zA-Z])", "\n", value)
                    value = re.sub(r"\\t(?![a-zA-Z])", "\t", value)
                    result[key] = value
        return result


_REWRITE_SYSTEM_PROMPT = """你是一名资深资讯编辑。请在不改变事实、人物、机构、时间和数据的前提下，对稿件进行深度洗稿改写。

要求：
1. 重新拟定标题，保持核心事实不变，彻底去除来源稿痕迹
2. 将摘要重写为100至200字
3. 正文要大幅改写：重组段落结构、调整叙述顺序、替换句式与表达方式，与原文形成明显差异，但信息完整、意思不变
4. 正文保持原文的 Markdown 格式：标题层级、列表、表格、代码块原样保留，代码块内的代码内容不得改动
5. 正文中的图片语法 ![描述](链接) 必须原样保留，链接一字不差，不得新增、删除或修改任何图片链接
6. 去除“据外媒”“原标题”等来源痕迹，不得补充原文没有的事实
7. 标题中严禁出现媒体名、网站名、平台名、域名、栏目名或“某某网：”“某某电”“—某某财经”等来源署名
8. 只输出JSON，不要输出任何其他内容，格式为：
{"title":"改写标题","summary":"改写摘要","content":"改写正文"}"""


def rewrite_article(title: str, summary: str, content: str, source_name: str = "") -> dict[str, str] | None:
    """调用 DeepSeek 深度洗稿；失败返回 None（调用方降级使用原文）。"""
    api_key = os.getenv("DEEPSEEK_API_KEY") or ""
    if not api_key:
        logger.warning("DEEPSEEK_API_KEY 未配置，跳过洗稿")
        return None
    api_url = os.getenv("DEEPSEEK_API_URL") or "https://api.deepseek.com/v1/chat/completions"
    model = os.getenv("DEEPSEEK_MODEL") or "deepseek-chat"
    max_chars = int(os.getenv("REWRITE_MAX_INPUT_CHARS") or "12000")
    max_tokens = int(os.getenv("REWRITE_MAX_TOKENS") or "4096")

    user_prompt = f"""来源网站（仅用于识别并删除，禁止出现在新标题中）：{source_name or "未提供"}

原标题：{title}

原摘要：{summary or "无"}

原正文：
{(content or "")[:max_chars]}

请输出改写结果JSON。"""

    try:
        with httpx.Client(timeout=90) as client:
            resp = client.post(
                api_url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": _REWRITE_SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.7,
                    "max_tokens": max_tokens,
                },
            )
            resp.raise_for_status()
            content_text = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
        result = _parse_rewrite_json(content_text)
        if not isinstance(result, dict):
            raise ValueError("模型输出不是 JSON 对象")

        rewritten: dict[str, str] = {}
        for field in ("title", "summary", "content"):
            value = result.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"模型输出字段 {field} 为空")
            rewritten[field] = value.strip()
        if not _validate_rewritten_images(content or "", rewritten["content"]):
            rewritten["content"] = (content or "").strip()
        cleaned_title = strip_source_from_title(rewritten["title"], source_name)
        if not cleaned_title:
            cleaned_title = strip_source_from_title(title, source_name)
        if not cleaned_title:
            raise ValueError("标题去除来源署名后为空")
        rewritten["title"] = cleaned_title
        return rewritten
    except Exception as e:  # noqa: BLE001 - 洗稿失败必须降级而不是中断流水线
        logger.error("DeepSeek 洗稿失败: title=%s, error=%s", title[:30], e)
        return None


# ---------------------------------------------------------------------------
# 入库流水线
# ---------------------------------------------------------------------------


def _parse_publish_time(value: str | None) -> datetime:
    if value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
        except (ValueError, TypeError):
            pass
    return datetime.now()


def _rewrite_enabled() -> bool:
    return (os.getenv("REWRITE_ENABLED") or "true").lower() in ("1", "true", "yes", "on")


def ingest_keyword(keyword: str, count: int = 10, batch_no: str | None = None) -> dict[str, Any]:
    """对单个关键词执行 搜索->查重->洗稿->入库，返回统计与新增文章。"""
    batch_no = batch_no or datetime.now().strftime("%Y%m%d%H%M%S")
    title_days = int(os.getenv("DEDUP_TITLE_DAYS") or "7")
    stats: dict[str, Any] = {"keyword": keyword, "result": 0, "new": 0, "dup": 0, "fail": 0, "articles": []}

    data = prism_search(keyword, count=count, need_content=True)
    if "error" in data:
        stats["error"] = data["error"]
        return stats

    web_results = (data.get("Result") or {}).get("WebResults") or []
    stats["result"] = len(web_results)

    db = _get_session()
    try:
        for item in web_results:
            try:
                source_url = item.get("Url") or ""
                if not source_url:
                    stats["fail"] += 1
                    continue
                url_hash = _url_hash(source_url)
                title = (item.get("Title") or "")[:512]

                summary = item.get("Summary") or ""
                content = item.get("Content") or ""
                site_name = item.get("SiteName") or ""
                source_kind = normalize_source_type(item.get("SourceType"))
                dup = _is_dup(db, url_hash, title, title_days)
                if dup:
                    if dup == "url" and _merge_article_content(
                        db, url_hash, content=content, summary=summary, source_type=source_kind
                    ):
                        db.commit()
                        logger.info("补齐已有文章正文: url=%s", source_url)
                    stats["dup"] += 1
                    continue
                rewritten_flag = 0

                if _rewrite_enabled():
                    rewrite_result = rewrite_article(title, summary, content, source_name=site_name)
                    if rewrite_result:
                        title = rewrite_result["title"][:512]
                        summary = rewrite_result["summary"]
                        content = rewrite_result["content"]
                        rewritten_flag = 1

                # 即使洗稿失败，也不允许入库标题保留来源署名
                cleaned_title = strip_source_from_title(title, site_name)
                if not cleaned_title:
                    raise ValueError("标题去除来源署名后为空")
                title = cleaned_title[:512]
                content = content.strip()
                if not content:
                    raise ValueError("正文为空，拒绝入库")

                article = FinArticle(
                    batch_no=batch_no,
                    keyword=keyword[:255],
                    title=title,
                    site_name=site_name[:255],
                    source_type=source_kind,
                    source_url=source_url[:1024],
                    url_hash=url_hash,
                    snippet=(item.get("Snippet") or summary or "")[:1024],
                    summary=summary,
                    content=content,
                    publish_time=_parse_publish_time(item.get("PublishTime")),
                    logo_url=(item.get("LogoUrl") or "")[:1024],
                    rank_score=str(item.get("RankScore") or "0")[:32],
                    auth_info_des=(item.get("AuthInfoDes") or "")[:64],
                    auth_info_level=int(item.get("AuthInfoLevel") or 0),
                    fetch_date=date.today(),
                    rewritten=rewritten_flag,
                    article_type=1,
                    category=_classify_category(keyword, title, summary),
                )
                db.add(article)
                db.commit()
                stats["new"] += 1
                stats["articles"].append(
                    {"id": article.id, "title": title, "source_url": source_url, "rewritten": bool(rewritten_flag)}
                )
            except Exception as e:  # noqa: BLE001 - 单条失败不影响整批
                stats["fail"] += 1
                logger.error("处理搜索结果失败: url=%s, error=%s", item.get("Url"), e)
                db.rollback()
    finally:
        db.close()

    logger.info(
        "关键词入库完成: %s, 结果=%d, 新增=%d, 重复=%d, 失败=%d",
        keyword, stats["result"], stats["new"], stats["dup"], stats["fail"],
    )
    return stats


@tool("ingest_financial_news", parse_docstring=True)
def ingest_financial_news_tool(keywords: list[str], max_results_per_keyword: int = 10) -> str:
    """Search financial news via Prism and store rewritten articles in MySQL.

    Uses URL/title deduplication for the internal washing/ingestion pipeline.
    The financial product exposes this workflow through scheduled reports and
    REST ingestion; one-off report summaries use the existing conversation flow.

    Args:
        keywords: List of Chinese search keywords, e.g. ["今日宏观经济新闻", "今日股市证券新闻"]. Pass 1-5 keywords.
        max_results_per_keyword: Max search results processed per keyword. Default 10.
    """
    if not keywords:
        return json.dumps({"error": "keywords 不能为空"}, ensure_ascii=False)
    keywords = [str(k).strip()[:100] for k in keywords[:5] if str(k).strip()]
    try:
        max_results_per_keyword = max(1, min(int(max_results_per_keyword), 20))
    except (TypeError, ValueError):
        max_results_per_keyword = 10

    batch_no = datetime.now().strftime("%Y%m%d%H%M%S")
    total = {"batch_no": batch_no, "keywords": len(keywords), "result": 0, "new": 0, "dup": 0, "fail": 0, "details": []}
    for kw in keywords:
        stats = ingest_keyword(kw, count=max_results_per_keyword, batch_no=batch_no)
        total["result"] += stats["result"]
        total["new"] += stats["new"]
        total["dup"] += stats["dup"]
        total["fail"] += stats["fail"]
        total["details"].append(stats)
    return json.dumps(total, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# 查询（供 REST API 使用）
# ---------------------------------------------------------------------------


def _article_brief(a: FinArticle) -> dict[str, Any]:
    return {
        "id": a.id,
        "title": a.title,
        "site_name": a.site_name,
        "source_type": normalize_source_type(a.source_type),
        "source_url": a.source_url,
        "summary": a.summary,
        "content_available": bool(str(a.content or "").strip()),
        "publish_time": a.publish_time.isoformat() if a.publish_time else None,
        "fetch_date": a.fetch_date.isoformat() if a.fetch_date else None,
        "keyword": a.keyword,
        "category": a.category,
        "rewritten": bool(a.rewritten),
        "batch_no": a.batch_no,
    }


def list_articles(
    fetch_date: str | None = None,
    keyword: str | None = None,
    category: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """分页查询已入库文章（不含正文，按发布时间倒序，最新在前）。"""
    page = max(1, page)
    page_size = max(1, min(page_size, 100))
    db = _get_session()
    try:
        stmt = select(FinArticle).where(FinArticle.is_deleted == 0)
        count_stmt = select(func.count(FinArticle.id)).where(FinArticle.is_deleted == 0)
        if fetch_date:
            stmt = stmt.where(FinArticle.fetch_date == date.fromisoformat(fetch_date))
            count_stmt = count_stmt.where(FinArticle.fetch_date == date.fromisoformat(fetch_date))
        if keyword:
            stmt = stmt.where(FinArticle.keyword.contains(keyword))
            count_stmt = count_stmt.where(FinArticle.keyword.contains(keyword))
        if category:
            stmt = stmt.where(FinArticle.category == category)
            count_stmt = count_stmt.where(FinArticle.category == category)
        total = db.scalar(count_stmt) or 0
        rows = db.scalars(
            stmt.order_by(FinArticle.publish_time.desc(), FinArticle.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return {"total": total, "page": page, "page_size": page_size, "items": [_article_brief(a) for a in rows]}
    finally:
        db.close()


def category_summary(latest: int = 3) -> dict[str, Any]:
    """四大栏目各自的总量与最新 N 篇（主页卡片数据源）。"""
    db = _get_session()
    try:
        out: dict[str, Any] = {}
        totals = dict(db.execute(select(FinArticle.category, func.count(FinArticle.id)).where(
            FinArticle.is_deleted == 0, FinArticle.category.in_(CATEGORY_KEYS)
        ).group_by(FinArticle.category)).all())
        for cat in CATEGORY_KEYS:
            base = select(FinArticle).where(FinArticle.is_deleted == 0, FinArticle.category == cat)
            total = totals.get(cat, 0)
            rows = db.scalars(base.order_by(FinArticle.publish_time.desc(), FinArticle.id.desc()).limit(latest)).all()
            out[cat] = {"total": total, "latest": [_article_brief(a) for a in rows]}
        return out
    finally:
        db.close()


def get_article(article_id: int) -> dict[str, Any] | None:
    """查询单篇文章详情（含 Markdown 正文）。"""
    db = _get_session()
    try:
        a = db.get(FinArticle, article_id)
        if not a or a.is_deleted:
            return None
        return {
            "id": a.id,
            "title": a.title,
            "site_name": a.site_name,
            "source_type": normalize_source_type(a.source_type),
            "source_url": a.source_url,
            "snippet": a.snippet,
            "summary": a.summary,
            "content": a.content,
            "publish_time": a.publish_time.isoformat() if a.publish_time else None,
            "fetch_date": a.fetch_date.isoformat() if a.fetch_date else None,
            "keyword": a.keyword,
            "category": a.category,
            "rewritten": bool(a.rewritten),
            "auth_info_des": a.auth_info_des,
            "batch_no": a.batch_no,
        }
    finally:
        db.close()
