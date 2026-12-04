"""Render the eight approved editorial layouts with escaped report data and a real QR."""
from __future__ import annotations

import base64
import html
import io
import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import qrcode
from qrcode.image.svg import SvgPathImage

from prism_ext.provenance import source_label, source_notice, source_type, source_types

_ROOT = Path(__file__).with_name('share_templates')
_TOKEN = re.compile(r'@@([a-z_]+)@@')
_ITEM_STYLE = """
.section.news-item{display:block!important}
.news-item .item-kicker{display:flex;align-items:center;gap:8px;min-width:0;margin:0 0 10px}
.news-item .item-number{display:inline-flex;align-items:center;justify-content:center;flex:0 0 26px;width:26px;height:26px;border-radius:8px;background:rgba(100,125,160,.1);font-size:12px;line-height:16px;font-weight:650}
.news-item .item-category{display:inline-flex;align-items:center;min-height:26px;padding:3px 9px;border-radius:8px;background:rgba(100,125,160,.08);font-size:12px;line-height:18px;font-weight:600;white-space:nowrap}
.news-item .item-title{display:block!important;width:100%;margin:0 0 10px!important;font-size:18px!important;line-height:1.55!important;font-weight:650!important;letter-spacing:normal!important;text-align:left!important}
.news-item .item-title:before,.news-item .item-title:after{display:none!important;content:none!important}
.news-item .item-title-link{display:inline;color:inherit;text-decoration:none;overflow-wrap:anywhere;-webkit-tap-highlight-color:transparent}
.news-item .item-title-link:active{opacity:.68}
.news-item .item-title-link:focus-visible{outline:2px solid currentColor;outline-offset:4px;border-radius:2px}
.news-item .item-title-arrow{display:inline-block;margin-left:5px;font-size:18px;font-weight:400;opacity:.5}
.news-item .item-summary{margin:0!important;font-size:14px!important;line-height:1.75!important;text-align:left!important;white-space:pre-line}
.news-item .item-meta{display:block;margin-top:12px;font-size:11px;line-height:18px;opacity:.72}
.news-item .item-meta time{font:inherit}
.source-badge{display:inline-block;padding:2px 7px;margin-right:8px;border:1px solid currentColor;border-radius:6px;font-size:11px;line-height:18px}
.source-notice{margin:20px 0 8px;padding:12px 14px;border:1px solid currentColor;border-radius:10px;font-size:12px;line-height:1.8;opacity:.85;white-space:pre-line}
"""


def _esc(value: object) -> str:
    return html.escape(str(value or ''), quote=True)


def _fill(template: str, values: dict[str, str]) -> str:
    # One pass: user text that resembles a placeholder remains literal text.
    return _TOKEN.sub(lambda m: values[m[1]], template)


@lru_cache(maxsize=8)
def _layout(key: str) -> dict[str, str]:
    return json.loads((_ROOT / f'{key}.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def _font() -> str:
    data = base64.b64encode((_ROOT / 'Manrope.ttf').read_bytes()).decode('ascii')
    return "@font-face{font-family:Manrope;src:url(data:font/ttf;base64," + data + ") format('truetype');font-weight:200 800;font-display:swap}"


def qr_data_url(url: str) -> str:
    """Self-contained SVG with a four-module quiet zone, encoding this exact share URL."""
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4, box_size=8)
    code.add_data(url)
    code.make(fit=True)
    buffer = io.BytesIO()
    code.make_image(image_factory=SvgPathImage).save(buffer)
    return 'data:image/svg+xml;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')


def _attribution(item: dict) -> str:
    return _esc(str(item.get('publish_time') or '')[:16].replace('T', ' '))


def _item_title(item: dict, share_url: str) -> str:
    title = _esc(item.get('title'))
    try:
        article_id = int(item.get('id') or 0)
    except (TypeError, ValueError):
        article_id = 0
    if article_id <= 0:
        return title
    href = f"{share_url.rstrip('/')}/article/{article_id}"
    return f'<a class="item-title-link" href="{_esc(href)}">{title}<span class="item-title-arrow" aria-hidden="true">›</span></a>'


def render_layout(report: dict, key: str, share_url: str) -> str:
    layout = _layout(key)
    sections = [s for s in report.get('sections', []) if isinstance(s, dict)]
    rows = []
    for section in sections:
        for item in section.get('items') or []:
            if not isinstance(item, dict):
                continue
            badge = f'<span class="source-badge" data-source-type="{source_type(item.get("source_type"))}">{_esc(source_label(item.get("source_type")))}</span>'
            item_template = layout['item'].replace('<div class="item-meta">', '<div class="item-meta">' + badge)
            rows.append(_fill(item_template, {
                'item_title': _item_title(item, share_url),
                'item_summary': _esc(item.get('summary') or item.get('content')),
                'category': _esc(section.get('category') or '资讯'),
                'number': str(len(rows) + 1),
                'attribution': _attribution(item),
            }))
    notice = source_notice(source_types(report))
    if notice:
        rows.append('<aside class="source-notice" role="note">' + _esc(notice) + '</aside>')
    date = str(report.get('date') or datetime.now().strftime('%Y年%m月%d日'))
    # Decorative day follows the report date, including ISO-formatted API dates.
    match = re.search(r'\d{4}[年/-]\d{1,2}[月/-](\d{1,2})', date)
    return _fill(layout['page'], {
        'font': _font() + _ITEM_STYLE,
        'title': _esc(report.get('title') or '财经日报'),
        'date': _esc(date),
        'day': _esc(match[1] if match else ''),
        'summary': _esc(report.get('summary') or f'本期整理 {len(rows)} 条资讯，点击标题可查看详情。'),
        'subtitle': _esc(' · '.join(dict.fromkeys(str(s.get('category') or '资讯') for s in sections))),
        'items': ''.join(rows),
        'qr': qr_data_url(share_url),
    })
