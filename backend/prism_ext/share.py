"""财经日报分享页生成：HTML 分享链接 + 截图图片。

- generate_share_report(): 由结构化 JSON 生成一个美观的单文件 HTML 分享页
- capture_screenshot():      调用本机 Edge/Chrome 无头模式截图为 PNG
- create_share_report_tool:  暴露给 deer-flow 智能体的 LangChain 工具

生成的文件保存在 DEER_FLOW_HOME/share/ 下，由 prism_ext.server 的路由对外提供。
"""

from __future__ import annotations

import html as html_mod
import io
import json
import logging
import os
import re
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from langchain.tools import ToolRuntime, tool
from markdown_it import MarkdownIt
from markdownify import markdownify
from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, or_, select
from sqlalchemy.dialects.mysql import BIGINT as MYSQL_BIGINT
from sqlalchemy.orm import Session

from prism_ext import credits as credit_service
from prism_ext import obs_storage
from prism_ext.ingest import FinArticle, _Base, _classify_category, _get_session, _url_hash
from prism_ext.provenance import bind_tool_sources, source_label, source_notice, source_type, source_types
from prism_ext.share_layouts import qr_data_url, render_layout

logger = logging.getLogger(__name__)

_ARTICLE_MD = MarkdownIt('commonmark', {'html': False, 'breaks': True}).enable('table')


def _render_article_content(value: object) -> str:
    """Render stored Markdown/HTML into a safe, readable article body.

    Raw HTML is converted to Markdown first, then parsed with raw HTML disabled;
    this keeps headings/tables/links while preventing scripts, event handlers and
    embedded frames from entering the public share page.
    """
    text = str(value or '').replace('\r\n', '\n').strip()
    if not text:
        return '<p class="article-empty">暂无正文内容</p>'
    # Remove executable blocks and their text before converting HTML.
    text = re.sub(r'<\s*(script|style|iframe|object|embed|form)\b[^>]*>.*?<\s*/\s*\1\s*>', '', text, flags=re.I | re.S)
    if re.search(r'<\s*(?:article|section|div|p|h[1-6]|table|ul|ol|blockquote|pre|a|img)\b', text, re.I):
        text = markdownify(text, strip=['script', 'style', 'iframe', 'object', 'embed', 'form'])
    # Keep the label but never preserve dangerous URL schemes as visible markup.
    text = re.sub(r'\[([^\]]+)\]\(\s*(?:javascript|vbscript|data):[^)]*\)', r'\1', text, flags=re.I)
    rendered = _ARTICLE_MD.render(text)
    # markdown-it validates link protocols, but images are intentionally removed
    # from public articles to avoid tracking pixels and broken remote layouts.
    rendered = re.sub(r'<img\b[^>]*>', '', rendered, flags=re.I)
    return rendered or '<p class="article-empty">暂无正文内容</p>'


class FinShare(_Base):
    """A user-created share; article text is read through FinShareArticle."""

    __tablename__ = 'fin_share'
    __table_args__ = {'comment': '财经日报分享记录'}

    id = Column(Integer, primary_key=True, autoincrement=True, comment='自增主键')
    share_id = Column(String(32), nullable=False, unique=True, comment='分享业务唯一标识')
    owner_user_id = Column(String(64), ForeignKey("fin_user.id"), nullable=False, index=True, comment='分享人用户 ID')
    title = Column(String(512), nullable=False, comment='分享页标题')
    summary = Column(Text, nullable=True, comment='分享页阅读摘要')
    report_date = Column(String(32), default='', nullable=False, comment='日报展示日期')
    template = Column(String(32), default='classic', nullable=False, comment='分享页模板标识')
    share_url = Column(String(1024), nullable=False, comment='公开分享页完整地址')
    image_url = Column(String(1024), default='', nullable=False, comment='分享长图完整地址')
    created_at = Column(DateTime, default=datetime.now, nullable=False, comment='分享创建时间')


class FinShareArticle(_Base):
    """Ordered many-to-many relation between a share and the article catalogue."""

    __tablename__ = 'fin_share_article'
    __table_args__ = (
        UniqueConstraint('share_id', 'article_id', name='uq_fin_share_article'),
        Index('ix_fin_share_article_order', 'share_id', 'sort_order'),
        {'comment': '分享与资讯文章关联'},
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment='自增主键')
    share_id = Column(String(32), ForeignKey('fin_share.share_id', ondelete='CASCADE'), nullable=False, comment='分享业务唯一标识')
    # 现有 MySQL fin_article.id 为 BIGINT UNSIGNED，外键属性必须完全一致。
    article_id = Column(BigInteger().with_variant(MYSQL_BIGINT(unsigned=True), 'mysql'), ForeignKey('fin_article.id'), nullable=False, index=True, comment='关联资讯文章 ID')
    category = Column(String(32), default='', nullable=False, comment='分享时的资讯栏目名称')
    sort_order = Column(Integer, nullable=False, comment='文章在分享页中的排序号')


class FinShareUnlock(_Base):
    """Persistent owner entitlement for reading share-visitor statistics."""

    __tablename__ = 'fin_share_unlock'
    __table_args__ = (
        UniqueConstraint('owner_user_id', 'mode', 'scope_key', name='uq_fin_share_unlock_scope'),
        Index('ix_fin_share_unlock_owner_date', 'owner_user_id', 'unlock_date'),
        {'comment': '分享统计数据解锁权益'},
    )

    id = Column(Integer, primary_key=True, autoincrement=True, comment='自增主键')
    owner_user_id = Column(String(64), ForeignKey("fin_user.id"), nullable=False, index=True, comment='解锁权益所属用户 ID')
    share_id = Column(String(32), ForeignKey('fin_share.share_id', ondelete='CASCADE'), nullable=False, comment='发起解锁的分享业务标识')
    mode = Column(String(16), nullable=False, comment='解锁方式：single=本条当日，day=全部记录当日不限次')
    scope_key = Column(String(64), nullable=False, comment='权益范围键：单次为分享 ID 加日期，当日为日期')
    unlock_date = Column(String(10), nullable=False, comment='解锁发生日期，格式 YYYY-MM-DD')
    created_at = Column(DateTime, default=datetime.now, nullable=False, comment='解锁权益创建时间')


_CATEGORY_COLORS = {
    "宏观": "#6C5CE7",
    "银行": "#3B82F6",
    "基金": "#10B981",
    "证券": "#FF6B6B",
    "保险": "#F59E0B",
    "期货": "#0EA5E9",
    "外汇": "#8B5CF6",
    "债券": "#14B8A6",
}

_BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def _share_dir() -> Path:
    home = os.getenv("DEER_FLOW_HOME")
    base = Path(home) if home else Path(__file__).resolve().parent.parent / ".deer-flow"
    d = base / "share"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _share_base_url() -> str:
    return (os.getenv("SHARE_BASE_URL") or "http://127.0.0.1:8001").rstrip("/")


def _find_browser() -> str | None:
    for name in ("msedge", "chrome", "chromium"):
        p = shutil.which(name)
        if p:
            return p
    for p in _BROWSER_CANDIDATES:
        if Path(p).exists():
            return p
    return None


def _esc(s: object) -> str:
    return html_mod.escape(str(s or ""), quote=True)


_BASE_CSS = """
  * { margin:0; padding:0; box-sizing:border-box; }
  body { display:flex; justify-content:center; padding:28px 12px;
         font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif; }
  .page { width:420px; max-width:100%; border-radius:24px; overflow:hidden; }
  .hero { position:relative; overflow:hidden; }
  .hero .kicker { font-size:12px; letter-spacing:2px; }
  .hero h1 { position:relative; z-index:1; }
  .sec { margin-bottom:18px; }
  .sec-head { display:flex; align-items:center; gap:8px; margin-bottom:10px; }
  .sec-tag { display:inline-flex; align-items:center; height:24px; padding:0 10px; border-radius:8px;
             color:#fff; font-size:13px; font-weight:600; }
  .sec-count { font-size:12px; }
  .item h3 { font-size:15px; line-height:1.5; }
  .item p { font-size:13px; line-height:1.7; }
  .item .meta { margin-top:10px; display:flex; align-items:center; gap:8px; font-size:12px; }
  .item .meta a { text-decoration:none; margin-left:auto; font-weight:500; }
  .footer { text-align:center; font-size:11px; line-height:1.8; }
"""

_CLASSIC_CSS = _BASE_CSS + """
  body { background:#EEF1F7; color:#1F2329; }
  .page { background:#F5F7FA; box-shadow:0 18px 50px rgba(20,24,48,.14); }
  .hero { background:linear-gradient(135deg,#1677FF 0%,#4096FF 60%,#69A7FF 100%); color:#fff; padding:30px 24px 24px; }
  .hero::after { content:""; position:absolute; right:-40px; top:-40px; width:160px; height:160px;
                 border-radius:50%; background:rgba(255,255,255,.12); }
  .hero::before { content:""; position:absolute; right:30px; bottom:-60px; width:120px; height:120px;
                  border-radius:50%; background:rgba(255,255,255,.08); }
  .hero .kicker { opacity:.85; }
  .hero h1 { font-size:24px; margin:8px 0 6px; letter-spacing:.5px; }
  .hero .date { font-size:13px; opacity:.9; }
  .hero .digest { margin-top:14px; font-size:13px; line-height:1.7; background:rgba(255,255,255,.14);
                  border-radius:12px; padding:10px 12px; position:relative; z-index:1; }
  .body { padding:18px 16px 8px; }
  .sec-count { color:#8B95A5; }
  .item { background:#fff; border-radius:14px; padding:14px; margin-bottom:10px;
          box-shadow:0 4px 14px rgba(60,87,145,.07); }
  .item .no { display:inline-flex; width:20px; height:20px; border-radius:6px; align-items:center;
              justify-content:center; font-size:12px; font-weight:700; color:#fff; margin-right:8px;
              vertical-align:2px; }
  .item h3 { display:inline; }
  .item p { margin-top:8px; color:#596579; }
  .item .meta { color:#8B95A5; }
  .item .meta a { color:#1677FF; }
  .footer { padding:16px 0 22px; color:#9AA4B5; }
  .footer b { color:#596579; }
"""

_DARK_CSS = _BASE_CSS + """
  body { background:#070D18; color:#DCE3F0; }
  .page { background:#0E1626; box-shadow:0 18px 60px rgba(0,0,0,.55); border:1px solid #1C2942; }
  .hero { background:
            linear-gradient(135deg,rgba(34,211,238,.16) 0%,rgba(163,230,53,.07) 100%),
            repeating-linear-gradient(0deg,transparent 0 23px,rgba(120,150,200,.06) 23px 24px),
            repeating-linear-gradient(90deg,transparent 0 23px,rgba(120,150,200,.06) 23px 24px),
            #0B1322;
          color:#fff; padding:30px 24px 24px; border-bottom:1px solid #1C2942; }
  .hero .kicker { color:#22D3EE; font-family:"SF Mono",Consolas,monospace; }
  .hero h1 { font-size:24px; margin:8px 0 6px; letter-spacing:1px; }
  .hero .date { font-size:13px; color:#8FA1BF; font-family:"SF Mono",Consolas,monospace; }
  .hero .digest { margin-top:14px; font-size:13px; line-height:1.7; background:rgba(34,211,238,.08);
                  border:1px solid rgba(34,211,238,.25); border-radius:12px; padding:10px 12px;
                  position:relative; z-index:1; color:#BFE9F2; }
  .body { padding:18px 16px 8px; }
  .sec-tag { border-radius:6px; box-shadow:0 0 12px rgba(34,211,238,.12); }
  .sec-count { color:#5C6E8F; font-family:"SF Mono",Consolas,monospace; }
  .item { background:#131E33; border:1px solid #1E2C4A; border-left:3px solid #22D3EE;
          border-radius:10px; padding:14px; margin-bottom:10px; }
  .item .no { display:inline-flex; min-width:24px; height:20px; padding:0 4px; border-radius:4px;
              align-items:center; justify-content:center; font-size:11px; font-weight:700;
              color:#22D3EE; background:rgba(34,211,238,.12); border:1px solid rgba(34,211,238,.35);
              margin-right:8px; vertical-align:2px; font-family:"SF Mono",Consolas,monospace; }
  .item h3 { display:inline; color:#F2F6FF; }
  .item p { margin-top:8px; color:#9AACC9; }
  .item .meta { color:#5C6E8F; }
  .item .meta a { color:#22D3EE; }
  .footer { padding:16px 0 22px; color:#44536F; }
  .footer b { color:#8FA1BF; }
"""

_MAGAZINE_CSS = _BASE_CSS + """
  body { background:#EDE6D6; color:#2B2620; }
  .page { background:#FBF7EE; box-shadow:0 18px 50px rgba(90,70,40,.18); border-radius:6px; }
  .hero { background:#FBF7EE; color:#2B2620; padding:26px 24px 18px; text-align:center;
          border-bottom:3px double #B8A888; }
  .hero .kicker { color:#B03A2E; letter-spacing:6px; font-weight:700; }
  .hero h1 { font-family:Georgia,"Songti SC","SimSun",serif; font-size:30px; margin:10px 0 6px;
             letter-spacing:4px; font-weight:700; }
  .hero .date { font-size:12.5px; color:#8A7B5C; letter-spacing:2px; }
  .hero .digest { margin:14px 8px 0; font-size:13px; line-height:1.9; color:#4A4132;
                  border-top:1px solid #D8CBB0; border-bottom:1px solid #D8CBB0; padding:10px 4px;
                  position:relative; z-index:1; text-align:justify; }
  .body { padding:18px 18px 8px; }
  .sec-head { border-bottom:2px solid #2B2620; padding-bottom:6px; margin-bottom:12px; }
  .sec-tag { background:transparent !important; color:#B03A2E; font-weight:700; font-size:15px;
             letter-spacing:3px; padding:0; height:auto; border-radius:0;
             font-family:Georgia,"Songti SC",serif; }
  .sec-count { color:#8A7B5C; margin-left:auto; }
  .item { padding:12px 2px; border-bottom:1px solid #E4D9C0; margin-bottom:0; }
  .item:last-child { border-bottom:none; }
  .item .no { display:inline; background:transparent !important; font-family:Georgia,serif;
              font-weight:700; font-size:17px; color:#B03A2E; margin-right:8px; }
  .item h3 { display:inline; font-family:Georgia,"Songti SC",serif; font-size:15.5px; }
  .item p { margin-top:6px; color:#5A5040; text-align:justify; }
  .item .meta { color:#A2937A; }
  .item .meta a { color:#B03A2E; }
  .footer { padding:16px 0 22px; color:#A2937A; }
  .footer b { color:#6B5D45; letter-spacing:2px; }
"""

_MINIMAL_CSS = _BASE_CSS + """
  body { background:#F4F4F2; color:#111827; }
  .page { background:#FFFFFF; box-shadow:0 10px 40px rgba(15,23,42,.10); border-radius:18px; }
  .hero { background:#FFFFFF; color:#111827; padding:32px 26px 20px; }
  .hero .kicker { color:#9CA3AF; letter-spacing:4px; font-size:11px; }
  .hero h1 { font-size:26px; margin:10px 0 4px; font-weight:800; letter-spacing:1px; }
  .hero h1::after { content:""; display:block; width:44px; height:4px; background:#111827;
                    border-radius:2px; margin-top:12px; }
  .hero .date { font-size:12.5px; color:#9CA3AF; margin-top:10px; }
  .hero .digest { margin-top:14px; font-size:13px; line-height:1.85; color:#4B5563;
                  position:relative; z-index:1; }
  .body { padding:8px 26px 8px; }
  .sec { margin-bottom:22px; }
  .sec-head { margin-bottom:12px; }
  .sec-tag { background:transparent !important; color:#111827; border:1.5px solid #111827;
             border-radius:999px; font-size:12px; height:26px; padding:0 14px; letter-spacing:2px; }
  .sec-count { color:#9CA3AF; margin-left:auto; }
  .item { padding:14px 0; border-top:1px solid #EEEFF1; }
  .item .no { display:inline; background:transparent !important; font-weight:800; font-size:13px;
              color:#C4C9D1; margin-right:10px; font-family:Georgia,serif; }
  .item h3 { display:inline; font-size:14.5px; font-weight:600; }
  .item p { margin-top:8px; color:#6B7280; }
  .item .meta { color:#9CA3AF; }
  .item .meta a { color:#111827; border-bottom:1px solid #111827; }
  .footer { padding:20px 0 26px; color:#B6BCC7; }
  .footer b { color:#6B7280; letter-spacing:1px; }
"""

_VIOLET_CSS = _BASE_CSS + """
  body { background:linear-gradient(135deg,#2E1A47 0%,#4A2B7A 55%,#7C3A8E 100%); color:#F3EFFF; }
  .page { background:rgba(255,255,255,.07); border:1px solid rgba(255,255,255,.16);
          box-shadow:0 24px 60px rgba(20,8,45,.5); }
  .hero { background:linear-gradient(135deg,rgba(139,92,246,.45),rgba(236,72,153,.30)); color:#fff;
          padding:30px 24px 24px; border-bottom:1px solid rgba(255,255,255,.14); }
  .hero::after { content:""; position:absolute; right:-50px; top:-50px; width:190px; height:190px;
                 border-radius:50%; background:radial-gradient(circle,rgba(236,72,153,.45),transparent 70%); }
  .hero .kicker { color:#D8B4FE; }
  .hero h1 { font-size:24px; margin:8px 0 6px; letter-spacing:1px; }
  .hero .date { font-size:13px; color:#C9B8E8; }
  .hero .digest { margin-top:14px; font-size:13px; line-height:1.75; background:rgba(255,255,255,.10);
                  border:1px solid rgba(255,255,255,.16); border-radius:12px; padding:10px 12px;
                  position:relative; z-index:1; color:#EDE7FB; }
  .body { padding:18px 16px 8px; }
  .sec-count { color:#B6A3DC; }
  .item { background:rgba(255,255,255,.92); border-radius:14px; padding:14px; margin-bottom:10px;
          box-shadow:0 6px 20px rgba(30,10,60,.25); color:#2A2140; }
  .item .no { display:inline-flex; width:20px; height:20px; border-radius:50%; align-items:center;
              justify-content:center; font-size:12px; font-weight:700; color:#fff; margin-right:8px;
              vertical-align:2px; }
  .item h3 { display:inline; }
  .item p { margin-top:8px; color:#5C5470; }
  .item .meta { color:#8E84A8; }
  .item .meta a { color:#8B5CF6; }
  .footer { padding:16px 0 22px; color:#B6A3DC; }
  .footer b { color:#EDE7FB; }
"""

_GREEN_CSS = _BASE_CSS + """
  body { background:#EAF6EF; color:#1E3A2B; }
  .page { background:#F6FBF7; box-shadow:0 18px 50px rgba(22,80,50,.14); }
  .hero { background:linear-gradient(135deg,#0E9F6E 0%,#34D399 60%,#6EE7B7 100%); color:#fff; padding:30px 24px 24px; }
  .hero::after { content:""; position:absolute; left:-30px; top:-50px; width:150px; height:150px;
                 border-radius:42% 58% 55% 45%/48% 45% 55% 52%; background:rgba(255,255,255,.14); }
  .hero::before { content:""; position:absolute; right:20px; bottom:-46px; width:110px; height:110px;
                  border-radius:50% 42% 55% 45%/55% 50% 50% 45%; background:rgba(255,255,255,.10); }
  .hero .kicker { opacity:.9; }
  .hero h1 { font-size:24px; margin:8px 0 6px; }
  .hero .date { font-size:13px; opacity:.92; }
  .hero .digest { margin-top:14px; font-size:13px; line-height:1.75; background:rgba(255,255,255,.16);
                  border-radius:12px; padding:10px 12px; position:relative; z-index:1; }
  .body { padding:18px 16px 8px; }
  .sec-count { color:#7A9484; }
  .item { background:#fff; border:1px solid #DFF0E5; border-radius:14px; padding:14px; margin-bottom:10px;
          box-shadow:0 4px 14px rgba(22,80,50,.06); }
  .item .no { display:inline-flex; width:20px; height:20px; border-radius:6px; align-items:center;
              justify-content:center; font-size:12px; font-weight:700; color:#fff; margin-right:8px;
              vertical-align:2px; }
  .item h3 { display:inline; }
  .item p { margin-top:8px; color:#4E6357; }
  .item .meta { color:#7A9484; }
  .item .meta a { color:#0E9F6E; }
  .footer { padding:16px 0 22px; color:#93AC9C; }
  .footer b { color:#4E6357; }
"""

_NAVY_CSS = _BASE_CSS + """
  body { background:#101C30; color:#1B2A41; }
  .page { background:#F4F6FA; box-shadow:0 22px 60px rgba(0,0,0,.45); border-radius:16px; }
  .hero { background:linear-gradient(160deg,#12142B 0%,#1B3A66 70%,#24487C 100%); color:#fff;
          padding:32px 24px 22px; border-bottom:3px solid #C9A34E; }
  .hero .kicker { color:#C9A34E; letter-spacing:3px; }
  .hero h1 { font-size:25px; margin:8px 0 6px; letter-spacing:1px; }
  .hero .date { font-size:13px; color:#A9BCD8; }
  .hero .digest { margin-top:14px; font-size:13px; line-height:1.75; border-left:3px solid #C9A34E;
                  padding:4px 0 4px 12px; position:relative; z-index:1; color:#D9E3F2; }
  .body { padding:18px 16px 8px; }
  .sec-head { border-bottom:1px solid #DCE3EE; padding-bottom:7px; }
  .sec-tag { border-radius:4px; }
  .sec-count { color:#8593AB; margin-left:auto; }
  .item { background:#fff; border:1px solid #E2E8F2; border-radius:10px; padding:14px; margin-bottom:10px; }
  .item .no { display:inline-flex; width:20px; height:20px; border-radius:4px; align-items:center;
              justify-content:center; font-size:12px; font-weight:700; color:#fff; margin-right:8px;
              vertical-align:2px; }
  .item h3 { display:inline; }
  .item p { margin-top:8px; color:#4B5B76; }
  .item .meta { color:#8593AB; }
  .item .meta a { color:#1B3A66; }
  .footer { padding:16px 0 22px; color:#97A5BC; }
  .footer b { color:#C9A34E; letter-spacing:1px; }
"""

_CRIMSON_CSS = _BASE_CSS + """
  body { background:#F7ECEC; color:#33210F; }
  .page { background:#FFF9F2; box-shadow:0 18px 50px rgba(140,30,20,.16); border:1px solid #F3DFC8; }
  .hero { background:linear-gradient(135deg,#B91C1C 0%,#DC2626 55%,#EF4444 100%); color:#fff;
          padding:30px 24px 24px; }
  .hero::after { content:""; position:absolute; right:-36px; top:-36px; width:150px; height:150px;
                 border-radius:50%; border:14px solid rgba(250,204,21,.28); }
  .hero .kicker { color:#FCD34D; letter-spacing:3px; }
  .hero h1 { font-size:25px; margin:8px 0 6px; letter-spacing:2px; }
  .hero .date { font-size:13px; color:#FBD9A8; }
  .hero .digest { margin-top:14px; font-size:13px; line-height:1.75; background:rgba(120,10,10,.28);
                  border:1px solid rgba(252,211,77,.4); border-radius:12px; padding:10px 12px;
                  position:relative; z-index:1; color:#FFF3D6; }
  .body { padding:18px 16px 8px; }
  .sec-count { color:#B89B7A; }
  .item { background:#fff; border:1px solid #F3E3D3; border-top:3px solid #DC2626; border-radius:10px;
          padding:14px; margin-bottom:10px; box-shadow:0 4px 12px rgba(140,30,20,.06); }
  .item .no { display:inline-flex; width:20px; height:20px; border-radius:6px; align-items:center;
              justify-content:center; font-size:12px; font-weight:700; color:#fff; margin-right:8px;
              vertical-align:2px; }
  .item h3 { display:inline; }
  .item p { margin-top:8px; color:#6B523D; }
  .item .meta { color:#B89B7A; }
  .item .meta a { color:#B91C1C; }
  .footer { padding:16px 0 22px; color:#C2A488; }
  .footer b { color:#B91C1C; letter-spacing:1px; }
"""


def _custom_css(theme: dict) -> str:
    """自定义配色模板：agent 按用户描述给出主色/辅助色/是否深色。"""
    primary = str(theme.get("primary") or "#1677FF")
    secondary = str(theme.get("secondary") or primary)
    dark = bool(theme.get("dark"))
    if dark:
        return _BASE_CSS + f"""
  body {{ background:#0D1220; color:#E3E9F5; }}
  .page {{ background:#141B2E; border:1px solid #232E4D; box-shadow:0 18px 55px rgba(0,0,0,.5); }}
  .hero {{ background:linear-gradient(135deg,{primary}33,{secondary}22),#101728; color:#fff;
          padding:30px 24px 24px; border-bottom:1px solid #232E4D; }}
  .hero .kicker {{ color:{primary}; }}
  .hero h1 {{ font-size:24px; margin:8px 0 6px; }}
  .hero .date {{ font-size:13px; color:#8FA1BF; }}
  .hero .digest {{ margin-top:14px; font-size:13px; line-height:1.75; background:{primary}14;
                  border:1px solid {primary}44; border-radius:12px; padding:10px 12px;
                  position:relative; z-index:1; }}
  .body {{ padding:18px 16px 8px; }}
  .sec-count {{ color:#5C6E8F; }}
  .item {{ background:#182238; border:1px solid #253257; border-radius:12px; padding:14px; margin-bottom:10px; }}
  .item .no {{ display:inline-flex; width:20px; height:20px; border-radius:6px; align-items:center;
              justify-content:center; font-size:12px; font-weight:700; color:#fff; margin-right:8px;
              vertical-align:2px; }}
  .item h3 {{ display:inline; color:#F0F4FF; }}
  .item p {{ margin-top:8px; color:#9AACC9; }}
  .item .meta {{ color:#5C6E8F; }}
  .item .meta a {{ color:{primary}; }}
  .footer {{ padding:16px 0 22px; color:#44536F; }}
  .footer b {{ color:#8FA1BF; }}
"""
    return _BASE_CSS + f"""
  body {{ background:#F0F2F6; color:#1F2329; }}
  .page {{ background:#F7F8FA; box-shadow:0 18px 50px rgba(20,24,48,.14); }}
  .hero {{ background:linear-gradient(135deg,{primary} 0%,{secondary} 100%); color:#fff; padding:30px 24px 24px; }}
  .hero::after {{ content:""; position:absolute; right:-40px; top:-40px; width:160px; height:160px;
                 border-radius:50%; background:rgba(255,255,255,.12); }}
  .hero .kicker {{ opacity:.85; }}
  .hero h1 {{ font-size:24px; margin:8px 0 6px; }}
  .hero .date {{ font-size:13px; opacity:.9; }}
  .hero .digest {{ margin-top:14px; font-size:13px; line-height:1.7; background:rgba(255,255,255,.14);
                  border-radius:12px; padding:10px 12px; position:relative; z-index:1; }}
  .body {{ padding:18px 16px 8px; }}
  .sec-count {{ color:#8B95A5; }}
  .item {{ background:#fff; border-radius:14px; padding:14px; margin-bottom:10px;
          box-shadow:0 4px 14px rgba(60,87,145,.07); }}
  .item .no {{ display:inline-flex; width:20px; height:20px; border-radius:6px; align-items:center;
              justify-content:center; font-size:12px; font-weight:700; color:#fff; margin-right:8px;
              vertical-align:2px; }}
  .item h3 {{ display:inline; }}
  .item p {{ margin-top:8px; color:#596579; }}
  .item .meta {{ color:#8B95A5; }}
  .item .meta a {{ color:{primary}; }}
  .footer {{ padding:16px 0 22px; color:#9AA4B5; }}
  .footer b {{ color:#596579; }}
"""


_PAGE_SHELL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__TITLE__</title>
<style>__CSS__</style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <div class="kicker">__KICKER__</div>
      <h1>__TITLE__</h1>
      <div class="date">__DATE__</div>
      __DIGEST__
    </div>
    <div class="body">
__SECTIONS__
    </div>
    <div class="footer">
      <b>__FOOTER__</b><br>
      内容由 AI 检索整理生成，仅供参考，不构成投资建议
    </div>
  </div>
</body>
</html>
"""

# 分享页模板：key -> 名称/描述/CSS/页眉英文标识/页脚文案
SHARE_TEMPLATES: dict[str, dict[str, str]] = {
    "classic": {
        "name": "经典蓝白",
        "desc": "清爽商务蓝渐变，卡片式排版，通用稳妥",
        "css": _CLASSIC_CSS,
        "kicker": "FINANCIAL DAILY",
        "footer": "财经日报 · AI 智能体生成",
    },
    "dark": {
        "name": "暗夜终端",
        "desc": "深色金融终端风，网格背景 + 霓虹点缀，数据感强",
        "css": _DARK_CSS,
        "kicker": "FIN·TERMINAL",
        "footer": "财经日报 · FIN TERMINAL",
    },
    "magazine": {
        "name": "杂志早报",
        "desc": "纸质报刊质感，衬线大标题，适合晨间推送",
        "css": _MAGAZINE_CSS,
        "kicker": "晨 间 财 经",
        "footer": "财经日报 · 晨间版",
    },
    "minimal": {
        "name": "极简商务",
        "desc": "大面积留白 + 细线分割，高级克制",
        "css": _MINIMAL_CSS,
        "kicker": "DAILY BRIEF",
        "footer": "财经日报 · DAILY BRIEF",
    },
    "violet": {
        "name": "紫色幻彩",
        "desc": "紫粉渐变磨砂玻璃质感，年轻科技感",
        "css": _VIOLET_CSS,
        "kicker": "AURORA DAILY",
        "footer": "财经日报 · AURORA",
    },
    "green": {
        "name": "翠绿清新",
        "desc": "清新薄荷绿，轻快明朗，适合轻松阅读",
        "css": _GREEN_CSS,
        "kicker": "FRESH DAILY",
        "footer": "财经日报 · FRESH",
    },
    "navy": {
        "name": "商务深蓝",
        "desc": "深蓝配鎏金，庄重正式，适合机构场景",
        "css": _NAVY_CSS,
        "kicker": "EXECUTIVE BRIEF",
        "footer": "财经日报 · EXECUTIVE",
    },
    "crimson": {
        "name": "中国红",
        "desc": "正红描金喜庆配色，适合节日与重大节点",
        "css": _CRIMSON_CSS,
        "kicker": "喜 报 速 递",
        "footer": "财经日报 · 喜报",
    },
}

DEFAULT_TEMPLATE = "classic"

# 最新日报草稿：第 2 步整理完清单后落盘，供后续生成/换模板直接复用，避免重复检索
_DRAFT_NAME = "latest_draft.json"


def _save_draft(report: dict) -> None:
    draft = {k: report.get(k) for k in ("title", "date", "summary", "sections")}
    (_share_dir() / _DRAFT_NAME).write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_draft() -> dict | None:
    p = _share_dir() / _DRAFT_NAME
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data.get("sections"), list) else None
    except (OSError, json.JSONDecodeError):
        return None


def _render_sections(sections: list[dict], share_url: str) -> str:
    parts: list[str] = []
    for sec in sections:
        cat = str(sec.get("category", "资讯"))
        color = _CATEGORY_COLORS.get(cat, "#1677FF")
        items = sec.get("items") or []
        rows = []
        for i, it in enumerate(items, 1):
            title = _esc(it.get("title"))
            try:
                article_id = int(it.get("id") or 0)
            except (TypeError, ValueError):
                article_id = 0
            if article_id > 0:
                href = _esc(f"{share_url.rstrip('/')}/article/{article_id}")
                title = f'<a href="{href}" style="color:inherit;text-decoration:none">{title} ›</a>'
            summary = _esc(it.get("summary") or it.get("content") or "")
            label = _esc(source_label(it.get("source_type")))
            ptime = _esc(str(it.get("publish_time") or "")[:16].replace("T", " "))
            rows.append(
                f'<div class="item"><span class="no" style="background:{color}">{i}</span>'
                f"<h3>{title}</h3>"
                f"<p>{summary}</p>"
                f'<div class="meta">{label} · {_esc(it.get("source"))} · <time>{ptime}</time></div></div>'
            )
        parts.append(
            f'<div class="sec"><div class="sec-head">'
            f'<span class="sec-tag" style="background:{color}">{_esc(cat)}</span>'
            f'<span class="sec-count">{len(items)} 条</span></div>'
            + "".join(rows)
            + "</div>"
        )
    notice = source_notice(source_types({"sections": sections}))
    if notice:
        parts.append('<aside class="source-notice" style="font-size:12px;line-height:1.7;padding:16px">' + _esc(notice) + '</aside>')
    return "\n".join(parts)


def _article_item(article: FinArticle) -> dict:
    return {
        'id': article.id,
        'title': article.title,
        'summary': article.summary or article.snippet or '',
        'url': article.source_url,
        'source': article.site_name,
        'source_type': source_type(article.source_type),
        'publish_time': article.publish_time.isoformat() if article.publish_time else '',
    }


def _report_content_gaps(report: dict) -> list[str]:
    """Return selected report titles that have no trustworthy stored body.

    This check is read-only: it never searches or fetches a source URL. It keeps
    the first share from publishing an article page that only contains a summary.
    """
    items = [
        item
        for section in report.get('sections') or []
        if isinstance(section, dict)
        for item in section.get('items') or []
        if isinstance(item, dict)
    ]
    ids: set[int] = set()
    urls: set[str] = set()
    for item in items:
        try:
            article_id = int(item.get('id', item.get('article_id')) or 0)
        except (TypeError, ValueError):
            article_id = 0
        if article_id > 0:
            ids.add(article_id)
        url = str(item.get('url') or '').strip()
        if url:
            urls.add(url)
    filters = []
    if ids:
        filters.append(FinArticle.id.in_(ids))
    if urls:
        filters.append(FinArticle.source_url.in_(urls))
    with _get_session() as db:
        rows = db.scalars(
            select(FinArticle).where(FinArticle.is_deleted == 0, or_(*filters))
        ).all() if filters else []
    by_id = {row.id: row for row in rows}
    by_url: dict[str, FinArticle] = {}
    for row in sorted(rows, key=lambda value: len(str(value.content or '')), reverse=True):
        if row.source_url:
            by_url.setdefault(row.source_url, row)
    missing: list[str] = []
    for item in items:
        if str(item.get('content') or '').strip():
            continue
        try:
            article_id = int(item.get('id', item.get('article_id')) or 0)
        except (TypeError, ValueError):
            article_id = 0
        article = by_id.get(article_id) if article_id else by_url.get(str(item.get('url') or '').strip())
        if article is None or not str(article.content or '').strip():
            missing.append(str(item.get('title') or '未命名资讯')[:80])
    return missing


def _report_from_database(report: dict) -> dict:
    """Resolve all selected article fields from fin_article; never trust client text."""
    ids: list[int] = []
    for section in report.get('sections') or []:
        for item in section.get('items') or []:
            value = item.get('id', item.get('article_id'))
            try:
                article_id = int(value)
            except (TypeError, ValueError):
                raise ValueError('分享文章必须来自已入库资讯') from None
            if article_id <= 0:
                raise ValueError('分享文章必须来自已入库资讯')
            ids.append(article_id)
    if not ids:
        raise ValueError('请至少选择一篇已入库资讯')
    if len(ids) != len(set(ids)):
        raise ValueError('同一篇文章不能重复选择')
    with _get_session() as db:
        articles = db.scalars(select(FinArticle).where(FinArticle.id.in_(ids), FinArticle.is_deleted == 0)).all()
        by_id = {article.id: article for article in articles}
        missing = [article_id for article_id in ids if article_id not in by_id]
        if missing:
            raise ValueError(f"文章不存在或已删除：{', '.join(map(str, missing))}")
        sections = []
        for section in report.get('sections') or []:
            items = [_article_item(by_id[int(item.get('id', item.get('article_id')))]) for item in section.get('items') or []]
            if items:
                sections.append({'category': str(section.get('category') or '资讯'), 'items': items})
        return {**report, 'sections': sections}


def _persist_share(report: dict, result: dict, owner_user_id: str) -> None:
    with _get_session() as db:
        record = FinShare(
            share_id=result['share_id'], owner_user_id=owner_user_id,
            title=str(result.get('title') or '财经日报')[:512], summary=str(report.get('summary') or ''),
            report_date=str(report.get('date') or '')[:32], template=str(result.get('template') or DEFAULT_TEMPLATE),
            share_url=result['share_url'], image_url=result.get('image_url') or '',
        )
        db.add(record)
        order = 0
        for section in report.get('sections') or []:
            for item in section.get('items') or []:
                db.add(FinShareArticle(
                    share_id=result['share_id'], article_id=int(item['id']),
                    category=str(section.get('category') or '资讯')[:32], sort_order=order,
                ))
                order += 1
        db.commit()


def load_share_report(share_id: str) -> dict | None:
    """Load a share and its current article content for public rendering."""
    with _get_session() as db:
        record = db.scalar(select(FinShare).where(FinShare.share_id == share_id))
        if record is None:
            return None
        rows = db.execute(
            select(FinShareArticle.category, FinShareArticle.sort_order, FinArticle)
            .join(FinArticle, FinArticle.id == FinShareArticle.article_id)
            .where(FinShareArticle.share_id == share_id, FinArticle.is_deleted == 0)
            .order_by(FinShareArticle.sort_order)
        ).all()
        sections: list[dict] = []
        by_category: dict[str, dict] = {}
        for category, _order, article in rows:
            section = by_category.get(category)
            if section is None:
                section = {'category': category, 'items': []}
                by_category[category] = section
                sections.append(section)
            section['items'].append(_article_item(article))
        report = {
            'title': record.title, 'summary': record.summary or '', 'date': record.report_date,
            'template': record.template, 'sections': sections,
        }
        metadata = {
            'share_id': record.share_id, 'share_url': record.share_url, 'image_url': record.image_url or None,
            'owner_user_id': record.owner_user_id,
            'title': record.title, 'template': record.template,
        }
        return {'report': report, 'share': metadata}


def render_stored_share(share_id: str) -> str | None:
    stored = load_share_report(share_id)
    if stored is None:
        return None
    report = stored['report']
    template = report.get('template') if report.get('template') in SHARE_TEMPLATES else DEFAULT_TEMPLATE
    return render_layout(report, template, stored['share']['share_url'])


def load_file_share_report(share_id: str) -> dict | None:
    path = _share_dir() / f'{share_id}.json'
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        report, result = data.get('report'), data.get('result')
        if not isinstance(report, dict) or not isinstance(result, dict):
            return None
        with _get_session() as db:
            report = ensure_report_article_ids(report, db)
        return {'report': report, 'share': result}
    except (OSError, ValueError, TypeError):
        return None


def render_file_share(share_id: str) -> str | None:
    stored = load_file_share_report(share_id)
    if stored is None:
        return None
    report = stored['report']
    template = report.get('template') if report.get('template') in SHARE_TEMPLATES else DEFAULT_TEMPLATE
    return render_layout(report, template, stored['share'].get('share_url') or f'{_share_base_url()}/share/{share_id}')


def load_share_article(share_id: str, article_id: int) -> dict | None:
    """Load an article only when it belongs to this share and is not deleted."""
    file_stored = load_file_share_report(share_id)
    if file_stored is not None:
        for section in file_stored['report'].get('sections') or []:
            for item in section.get('items') or []:
                if int(item.get('id') or item.get('article_id') or 0) == article_id:
                    with _get_session() as db:
                        article = db.get(FinArticle, article_id)
                        if article is None or article.is_deleted:
                            return None
                        return {
                            'share': {'share_id': share_id, 'share_url': file_stored['share'].get('share_url', ''), 'title': file_stored['report'].get('title', '财经日报')},
                            'article': {
                                **_article_item(article), 'category': section.get('category', '资讯'),
                                'content': article.content or article.summary or article.snippet or '',
                            },
                        }
        return None
    with _get_session() as db:
        row = db.execute(
            select(FinShare, FinShareArticle.category, FinArticle)
            .join(FinShareArticle, FinShareArticle.share_id == FinShare.share_id)
            .join(FinArticle, FinArticle.id == FinShareArticle.article_id)
            .where(
                FinShare.share_id == share_id,
                FinShareArticle.article_id == article_id,
                FinArticle.is_deleted == 0,
            )
        ).first()
        if row is None:
            return None
        record, category, article = row
        return {
            'share': {'share_id': record.share_id, 'share_url': record.share_url, 'title': record.title},
            'article': {
                **_article_item(article),
                'category': category,
                'content': article.content or article.summary or article.snippet or '',
            },
        }


def render_share_article(share_id: str, article_id: int) -> str | None:
    stored = load_share_article(share_id, article_id)
    if stored is None:
        return None
    share_info = stored['share']
    article = stored['article']
    content = _render_article_content(article['content'])
    published = _esc(str(article.get('publish_time') or '')[:16].replace('T', ' '))
    notice = source_notice([source_type(article.get('source_type'))])
    notice_html = '<aside class="article-footer">' + _esc(notice) + '</aside>' if notice else ''
    return f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(article['title'])}</title><style>
*{{box-sizing:border-box}}html,body{{margin:0;min-height:100%;background:#f2f5f9;color:#20324a}}
body{{font-family:Manrope,-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}}
.article-shell{{width:100%;max-width:720px;min-height:100vh;margin:0 auto;background:#fff;box-shadow:0 0 32px rgba(32,50,74,.06)}}
.article-header{{padding:24px 24px 28px;border-bottom:1px solid #edf0f4}}
.article-back{{display:inline-flex;align-items:center;min-height:36px;color:#476789;font-size:14px;text-decoration:none}}
.article-back:active{{opacity:.65}}.article-back:focus-visible{{outline:2px solid #476789;outline-offset:4px}}
.article-category{{display:inline-block;margin-top:24px;padding:4px 10px;border-radius:8px;background:#edf3fb;color:#476789;font-size:12px;line-height:18px}}
.article-title{{margin:14px 0 12px;font-size:28px;line-height:1.45;font-weight:700;letter-spacing:-.3px;overflow-wrap:anywhere}}
.article-time{{margin:0;color:#8492a6;font-size:13px;line-height:20px}}
.article-content{{padding:28px 24px 48px;font-size:16px;line-height:1.95;overflow-wrap:anywhere;color:#2d405b}}
.article-content h1,.article-content h2,.article-content h3,.article-content h4{{margin:26px 0 10px;line-height:1.45;color:#19385f}}
.article-content h1{{font-size:24px}}.article-content h2{{font-size:21px}}.article-content h3{{font-size:18px}}.article-content p{{margin:0 0 16px}}
.article-content ul,.article-content ol{{margin:0 0 18px;padding-left:24px}}.article-content li{{margin:6px 0}}
.article-content blockquote{{margin:18px 0;padding:12px 16px;border-left:4px solid #6b74c8;background:#f2f5ff;color:#60708d;border-radius:0 10px 10px 0}}
.article-content code{{padding:2px 5px;border-radius:5px;background:#eef2f8;font-size:.9em}}
.article-content pre{{margin:18px 0;padding:16px;overflow:auto;border-radius:10px;background:#17243a;color:#edf3ff;font-size:13px;line-height:1.65}}
.article-content pre code{{padding:0;background:transparent;color:inherit}}
.article-content table{{width:100%;margin:18px 0;border-collapse:collapse;font-size:13px;line-height:1.6;overflow:hidden;border:1px solid #e2e8f1;border-radius:8px}}
.article-content th,.article-content td{{padding:9px 10px;border:1px solid #e2e8f1;text-align:left;vertical-align:top}}
.article-content th{{background:#eef3fb;color:#385781;font-weight:600}}
.article-content a{{color:#3569a7;text-decoration:underline;text-underline-offset:3px}}
.article-empty{{color:#8492a6}}
.article-footer{{margin:0 24px;padding:20px 0 32px;border-top:1px solid #edf0f4;color:#98a3b2;font-size:12px;line-height:20px;text-align:center}}
@media(max-width:480px){{.article-header{{padding:18px 20px 24px}}.article-title{{font-size:25px}}.article-content{{padding:24px 20px 40px}}.article-footer{{margin:0 20px}}}}
</style></head><body><main class="article-shell"><header class="article-header">
<a class="article-back" href="{_esc(share_info['share_url'])}">← 返回日报</a>
<div><span class="article-category">{_esc(article['category'] or '资讯')}</span></div>
<h1 class="article-title">{_esc(article['title'])}</h1><p class="article-time"><time>{published}</time></p></header>
<article class="article-content">{content}</article>
<aside class="article-footer">{_esc(source_label(article.get("source_type")))}</aside>
{notice_html}
<footer class="article-footer">内容由 AI 整理，仅供参考，不构成投资建议</footer></main></body></html>'''


def attach_article_ids(report: dict, db: Session) -> dict:
    """Enrich report items by URL, then exact title for historically deduplicated URLs."""
    report_items = [item for section in report.get('sections') or [] for item in section.get('items') or []]
    urls = list(dict.fromkeys(str(item.get('url') or '') for item in report_items if item.get('url')))
    titles = list(dict.fromkeys(str(item.get('title') or '') for item in report_items if item.get('title')))
    if not urls and not titles:
        return report
    articles = db.scalars(
        select(FinArticle)
        .where(FinArticle.source_url.in_(urls) | FinArticle.title.in_(titles), FinArticle.is_deleted == 0)
    ).all()
    # Historical SHARE backfills may be newer than the catalogue row but contain
    # only a summary. Prefer the matching row with the longest stored body.
    articles.sort(
        key=lambda row: (
            bool(str(row.content or '').strip()),
            len(str(row.content or '')),
            row.id or 0,
        ),
        reverse=True,
    )
    by_url: dict[str, int] = {}
    by_title: dict[str, int] = {}
    for article in articles:
        if article.source_url:
            by_url.setdefault(article.source_url, article.id)
        if article.title:
            by_title.setdefault(article.title, article.id)
    used_ids: set[int] = set()
    sections = []
    for section in report.get('sections') or []:
        items = []
        for item in section.get('items') or []:
            candidates = (by_url.get(str(item.get('url') or '')), by_title.get(str(item.get('title') or '')))
            article_id = next((value for value in candidates if value and value not in used_ids), None)
            if article_id:
                used_ids.add(article_id)
                items.append({**item, 'id': article_id})
            else:
                items.append(dict(item))
        sections.append({**section, 'items': items})
    return {**report, 'sections': sections}


def ensure_report_article_ids(report: dict, db: Session) -> dict:
    """Backfill published-report items that were summarized after catalogue ingestion.

    Existing URL/title matches always win, preferring the matching row with the
    longest body. Only unresolved items with both a title and source URL are
    inserted, so every selectable item has a real article row. This function never
    performs a new search or fetches an external URL.
    """
    enriched = attach_article_ids(report, db)
    created = False
    updated = False
    # A single draft can contain the same source URL more than once (for
    # example when two search hits point at the same syndicated article).
    # Keep the IDs created during this pass so the unique URL hash constraint
    # remains idempotent within the draft as well as across requests.
    created_by_url: dict[str, int] = {}
    created_by_title: dict[str, int] = {}
    for section in enriched.get('sections') or []:
        for item in section.get('items') or []:
            if item.get('id'):
                body = str(item.get('content') or '').strip()
                if body:
                    article = db.get(FinArticle, int(item['id']))
                    if article is not None and len(body) > len(str(article.content or '').strip()):
                        article.content = body
                        if len(str(item.get('summary') or '').strip()) > len(str(article.summary or '').strip()):
                            article.summary = str(item.get('summary') or '').strip()
                        updated = True
                continue
            title = str(item.get('title') or '').strip()[:512]
            url = str(item.get('url') or '').strip()
            if not title or not url:
                continue
            duplicate_id = created_by_url.get(url) or created_by_title.get(title)
            if duplicate_id:
                item['id'] = duplicate_id
                continue
            summary = str(item.get('summary') or '')
            try:
                publish_time = datetime.fromisoformat(str(item.get('publish_time') or '').replace(' ', 'T'))
            except (TypeError, ValueError):
                publish_time = datetime.now()
            body = str(item.get('content') or '').strip() or None
            article = FinArticle(
                batch_no=f"SHARE-{datetime.now():%Y%m%d}", keyword='日报分享补录',
                title=title, site_name=str(item.get('source') or '')[:255], source_url=url[:1024],
                url_hash=_url_hash(url), snippet=summary[:1024], summary=summary, content=body,
                publish_time=publish_time, fetch_date=datetime.now().date(), rewritten=0, article_type=1,
                category=_classify_category(title, summary), is_deleted=0,
            )
            db.add(article)
            db.flush()
            item['id'] = article.id
            created_by_url[url] = article.id
            created_by_title[title] = article.id
            created = True
    if created or updated:
        db.commit()
    return enriched


def generate_share_report(report: dict) -> dict:
    """由结构化报告 dict 生成 HTML 分享页，返回 {share_id, html_path, share_url}。"""
    share_id = uuid.uuid4().hex[:12]
    title = str(report.get("title") or "财经日报")
    date_str = str(report.get("date") or datetime.now().strftime("%Y年%m月%d日 %A"))
    digest = str(report.get("summary") or "").strip()
    sections = report.get("sections") or []
    tpl_key = str(report.get("template") or DEFAULT_TEMPLATE)
    if tpl_key == "custom":
        # 自定义配色：按用户描述生成的 custom_theme
        tpl = {
            "css": _custom_css(report.get("custom_theme") or {}),
            "kicker": str(report.get("kicker") or "CUSTOM DAILY"),
            "footer": "财经日报 · 自定义风格",
        }
    else:
        tpl = SHARE_TEMPLATES.get(tpl_key, SHARE_TEMPLATES[DEFAULT_TEMPLATE])

    digest_html = f'<div class="digest">{_esc(digest)}</div>' if digest else ""
    share_url = f"{_share_base_url()}/share/{share_id}"
    page = (
        _PAGE_SHELL.replace("__CSS__", tpl["css"])
        .replace("__KICKER__", _esc(tpl["kicker"]))
        .replace("__FOOTER__", _esc(tpl["footer"]))
        .replace("__TITLE__", _esc(title))
        .replace("__DATE__", _esc(date_str))
        .replace("__DIGEST__", digest_html)
        .replace("__SECTIONS__", _render_sections(sections, share_url))
    )

    if tpl_key == "custom":
        qr = qr_data_url(share_url)
        page = page.replace('</body>', f'<div style="text-align:center;padding:24px;background:#fff;color:#53627f"><img width="112" height="112" src="{qr}" alt="扫码打开本页完整资讯"><p>扫码查看完整日报</p></div></body>')
    else:
        page = render_layout(report, tpl_key if tpl_key in SHARE_TEMPLATES else DEFAULT_TEMPLATE, share_url)

    html_path = _share_dir() / f"{share_id}.html"
    html_path.write_text(page, encoding="utf-8")
    return {
        "share_id": share_id,
        "html_path": str(html_path),
        "share_url": share_url,
        "template": tpl_key if (tpl_key in SHARE_TEMPLATES or tpl_key == "custom") else DEFAULT_TEMPLATE,
    }


def capture_screenshot(html_path: str, share_id: str, *, width: int = 452, height: int | None = None) -> str | None:
    """Measure and capture the complete document, including its QR footer.

    A private worker also supports tool calls made from an active asyncio loop;
    Playwright's sync driver cannot run directly inside that loop.
    """
    browser = _find_browser()
    if not browser:
        logger.warning("No Edge/Chrome found; skip screenshot")
        return None

    png_path = _share_dir() / f"{share_id}.png"

    def render() -> None:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as driver:
            engine = driver.chromium.launch(executable_path=browser, headless=True)
            try:
                page = engine.new_page(viewport={"width": width, "height": height or 800}, device_scale_factor=2)
                page.set_default_timeout(30000)
                page.goto(Path(html_path).resolve().as_uri(), wait_until="load")
                page.evaluate("document.fonts.ready")
                page.locator('img').evaluate_all("imgs => Promise.all(imgs.map(i => i.decode()))")
                document_height = page.evaluate("document.documentElement.scrollHeight")
                if document_height * 2 <= 14000:
                    page.screenshot(path=str(png_path), full_page=True, animations="disabled", timeout=60000)
                else:
                    # Chromium can silently clip tall raster layers at 2x. Capture
                    # viewport tiles to preserve sharp text and the QR at any length.
                    from PIL import Image

                    page.set_viewport_size({"width": width, "height": 800})
                    canvas = Image.new("RGB", (width * 2, document_height * 2), "white")
                    for offset in range(0, document_height, 800):
                        actual = page.evaluate("y => { window.scrollTo(0, y); return window.scrollY }", offset)
                        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                        tile = page.screenshot(animations="disabled", timeout=60000)
                        with Image.open(io.BytesIO(tile)) as bitmap:
                            canvas.paste(bitmap, (0, round(actual * 2)))
                    canvas.save(png_path)
            finally:
                engine.close()

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(render).result()
    except Exception as e:  # noqa: BLE001
        logger.error("Screenshot failed: %s: %s", type(e).__name__, str(e)[:200])
        return None
    return str(png_path) if png_path.exists() else None


def _build_share(
    report: dict, *, screenshot: bool = True, owner_user_id: str = '',
) -> dict:
    """Generate artifacts and persist user shares with normalized article links."""
    if owner_user_id:
        report = _report_from_database(report)
    else:
        with _get_session() as db:
            report = ensure_report_article_ids(report, db)
    info = generate_share_report(report)
    image_url = None
    if screenshot:
        png = capture_screenshot(info["html_path"], info["share_id"])
        if png:
            image_url = obs_storage.upload_share_image(png, info['share_id']) if obs_storage.enabled() else f"{_share_base_url()}/share/{info['share_id']}.png"
        else:
            raise RuntimeError('分享长图生成失败，请稍后重试')
    result = {
        "share_id": info["share_id"],
        "share_url": info["share_url"],
        "image_url": image_url,
        "title": str(report.get("title") or "财经日报"),
        "template": info.get("template", DEFAULT_TEMPLATE),
        "source_types": source_types(report),
        "source_notice": source_notice(source_types(report)),
    }
    (_share_dir() / f"{info['share_id']}.json").write_text(json.dumps({'report': report, 'result': result}, ensure_ascii=False), encoding='utf-8')
    if owner_user_id:
        _persist_share(report, result, owner_user_id)
    return result


FREE_TEMPLATES = frozenset({'classic', 'magazine', 'minimal'})


def build_share(
    report: dict, *, screenshot: bool = True, bill_template: bool = False,
    owner_user_id: str = '',
) -> dict:
    key = str(report.get('template') or DEFAULT_TEMPLATE)
    paid = bill_template and key not in FREE_TEMPLATES and (key in SHARE_TEMPLATES or key == 'custom')
    order = str(report.get('request_id') or uuid.uuid4().hex)
    if paid:
        if report.get('premium_confirmed') is not True:
            raise credit_service.TemplatePaymentError('此模板每次生成需 5 积分，请先确认', 409)
        # Persist the same correlation key in both order fingerprint and result manifest.
        report = {**report, 'request_id': order}
        previous = credit_service.reserve_template(order, report)
        if previous:
            return previous
    try:
        result = _build_share(report, screenshot=screenshot, owner_user_id=owner_user_id)
        if paid:
            credit_service.complete_template(order, result)
        return result
    except Exception:
        if paid:
            credit_service.complete_template(order, None)
        raise


@tool("save_report_draft", parse_docstring=True)
def save_report_draft_tool(report_json: str, runtime: ToolRuntime = None) -> str:
    """Save the structured news report JSON as the latest draft.

    A later create_share_report call (or a template switch) can reuse it WITHOUT
    re-searching. Call this right after organizing the news list, BEFORE asking
    whether to generate a share page. This does NOT generate anything visible.

    Args:
        report_json: A JSON string with fields: title, date, summary, sections (same structure as create_share_report, template not needed).
    """
    try:
        report = json.loads(report_json)
        if not isinstance(report, dict) or not isinstance(report.get("sections"), list):
            raise ValueError("report_json must be an object with a 'sections' array")
    except (json.JSONDecodeError, ValueError) as e:
        return json.dumps({"error": f"invalid report_json: {e}"}, ensure_ascii=False)
    try:
        bind_tool_sources(report, runtime)
        _save_draft(report)
    except OSError as e:
        return json.dumps({"error": str(e)[:200]}, ensure_ascii=False)
    n = sum(len(s.get("items") or []) for s in report["sections"] if isinstance(s, dict))
    return json.dumps({"saved": True, "sections": len(report["sections"]), "items": n}, ensure_ascii=False)


def _has_template_consent(report: dict, runtime: ToolRuntime | None) -> bool:
    """Authorize this exact paid request from the latest human turn, not tool args."""
    if runtime is None:
        return False
    for message in reversed(runtime.state.get('messages', [])):
        role = message.get('type', message.get('role')) if isinstance(message, dict) else getattr(message, 'type', None)
        if role not in ('human', 'user'):
            continue
        content = message.get('content', '') if isinstance(message, dict) else message.content
        if isinstance(content, list):
            content = '\n'.join(block if isinstance(block, str) else str(block.get('text', '')) for block in content if isinstance(block, (str, dict)))
        if not isinstance(content, str):
            return False
        for block in re.findall(r'```template-consent\s*\n(.*?)```', content, re.S):
            try:
                consent = json.loads(block)
            except (ValueError, TypeError):
                continue
            if isinstance(consent, dict) and (
                consent.get('template') == report.get('template')
                and consent.get('request_id') == report.get('request_id')
                and isinstance(consent.get('request_id'), str)
                and bool(consent['request_id'].strip())
                and consent.get('credits') == 5
            ):
                return True
        return False
    return False


@tool("create_share_report", parse_docstring=True)
def create_share_report_tool(report_json: str, runtime: ToolRuntime = None) -> str:
    """Generate a shareable HTML financial daily report page plus a screenshot image.

    Call this ONLY AFTER the user has confirmed they want a share page AND picked
    a template. Share the page as a link or post the screenshot to chat. Reuse the
    draft saved by save_report_draft without re-searching.

    Args:
        report_json: A JSON string. Preferred form: {"use_saved_draft": true,
            "template": "<key>"} reuses the saved draft and overrides the template.
            Full form: title, date, summary, template, sections.
            Template keys: "classic" 经典蓝白 / "dark" 暗夜终端 / "magazine" 杂志早报 /
            "minimal" 极简商务 / "violet" 紫色幻彩 / "green" 翠绿清新 /
            "navy" 商务深蓝 / "crimson" 中国红 (default "classic").
            classic/magazine/minimal are free. Other registered templates and
            custom cost 5 credits per generation: include premium_confirmed=true
            only after that charge is confirmed, and forward the UI request_id
            unchanged for retry protection. Screenshot/upload failures refund it.
            Use "custom" with custom_theme {"primary":"#hex","secondary":"#hex",
            "dark":bool} for a user-described palette, including saved-draft reuse.
            Sections: [{"category": 宏观/银行/基金/证券/保险/期货/外汇/债券,
            "items": [{"title", "summary", "content", "url", "source", "publish_time"}]}].
            Keep 3-6 items per section, summaries under 80 Chinese characters.
    """
    try:
        report = json.loads(report_json)
        if not isinstance(report, dict):
            raise ValueError("report_json must be an object")
        if report.get("use_saved_draft"):
            generation_options = {k: report[k] for k in ('premium_confirmed', 'request_id') if k in report}
            draft = _load_draft()
            if draft is None:
                return json.dumps(
                    {"error": "no_saved_draft: 没有找到已保存的草稿。请用对话中已整理的新闻内容构造完整 report_json（含 sections）重试，禁止重新检索。"},
                    ensure_ascii=False,
                )
            if report.get("template"):
                draft["template"] = report["template"]
            if report.get("custom_theme"):
                # 自定义配色也要随草稿一起带上，否则 custom 模板退化为默认蓝
                draft["custom_theme"] = report["custom_theme"]
            report = draft
            report.update(generation_options)
        if not isinstance(report.get("sections"), list):
            raise ValueError("report_json must contain a 'sections' array")
    except (json.JSONDecodeError, ValueError) as e:
        return json.dumps({"error": f"invalid report_json: {e}"}, ensure_ascii=False)

    if not json.loads(report_json).get('use_saved_draft'):
        bind_tool_sources(report, runtime)
    missing_content = _report_content_gaps(report)
    if missing_content:
        return json.dumps({
            "error": "article_content_required",
            "message": "首次分享需要保留每篇资讯的正文；以下资讯当前只有摘要，未生成空正文分享："
            + "、".join(missing_content[:5])
            + "。请从本轮已检索内容补充 content 后重新保存草稿，禁止重新检索。",
        }, ensure_ascii=False)
    key = str(report.get('template') or DEFAULT_TEMPLATE)
    if key not in FREE_TEMPLATES and (key in SHARE_TEMPLATES or key == 'custom'):
        if not _has_template_consent(report, runtime):
            return json.dumps({
                'error': 'template_confirmation_required',
                'message': '本次模板生成需要 5 积分，请展示模板选择卡片，由用户点击并确认后再生成。',
            }, ensure_ascii=False)

    try:
        # Keep payment confirmation when switching a saved draft.
        result = build_share(report, screenshot=True, bill_template=True)
    except Exception as e:  # noqa: BLE001
        logger.error("build_share failed: %s: %s", type(e).__name__, str(e)[:300])
        return json.dumps({"error": str(e)[:300]}, ensure_ascii=False)

    result["usage_hint"] = "Reply to the user with BOTH the share_url (HTML 分享链接) and the image_url (截图图片，用 Markdown 图片语法展示)."
    return json.dumps(result, ensure_ascii=False, indent=2)
