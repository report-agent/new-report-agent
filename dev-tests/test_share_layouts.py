"""Offline regressions for approved share layouts and saved-draft compatibility."""
import json
from pathlib import Path

import pytest

from prism_ext import share
from prism_ext.share_layouts import render_layout


@pytest.fixture
def report():
    return {
        'title': '财经观察 <script>alert(1)</script> @@items@@',
        'date': '2026-10-29',
        'summary': '政策与市场的动态摘要 & 来源',
        'sections': [{'category': '宏观', 'items': [
            {'id': 101, 'title': '动态标题 & <重点>', 'summary': '动态正文。' * 40, 'source': '数据来源',
             'url': 'https://news.example.org/a?x=1&y=2', 'publish_time': '2026-10-29T08:30:00'},
            {'id': 102, 'title': '第二条内容', 'summary': '正文', 'source': '来源未确认',
             'url': 'javascript:alert(1)', 'publish_time': '2026-10-29T09:00:00'},
        ]}],
    }


@pytest.mark.parametrize('key', list(share.SHARE_TEMPLATES))
def test_eight_layouts_escape_and_link_to_their_own_share(report, key, tmp_path, monkeypatch):
    monkeypatch.setattr(share, '_share_dir', lambda: tmp_path)
    monkeypatch.setattr(share, '_share_base_url', lambda: 'https://daily.example.org')
    report['template'] = key
    result = share.generate_share_report(report)
    page = Path(result['html_path']).read_text(encoding='utf8')
    assert result['template'] == key
    assert result['share_url'].startswith('https://daily.example.org/share/')
    assert '<script>' not in page
    assert '&lt;重点&gt;' in page
    assert 'javascript:' not in page
    assert '阅读原文' not in page
    assert '数据来源' not in page
    # A display source label cannot certify provenance; legacy items lacking
    # source_type keep the current explicit unknown-source badge.
    assert 'data-source-type="unknown"' in page
    assert '来源未确认' in page
    assert 'https://news.example.org/a?x=1&amp;y=2' not in page
    assert f'href="{result["share_url"]}/article/101"' in page
    assert 'class="section news-item"' in page
    assert 'class="item-kicker"' in page
    assert '<time>2026-10-29 08:30</time>' in page
    assert '来源见各条资讯' not in page
    assert '@@items@@' in page  # Literal title content is never interpreted as a slot.
    assert 'data:image/svg+xml;base64,' in page
    assert '示例二维码' not in page and '2026年10月29日' not in page
    assert '第二条内容' in page


def test_legacy_item_without_database_id_keeps_plain_text_title(report):
    report['sections'][0]['items'] = [{'title': '旧分享标题', 'summary': '旧摘要', 'url': 'https://news.example.org/old'}]
    page = render_layout(report, 'classic', 'https://daily.example.org/share/legacy')
    assert '<h2 class="item-title">旧分享标题</h2>' in page
    assert '/article/' not in page
    assert '阅读原文' not in page
    assert 'news.example.org' not in page


def test_unknown_template_falls_back(report, tmp_path, monkeypatch):
    monkeypatch.setattr(share, '_share_dir', lambda: tmp_path)
    report['template'] = '../../bad'
    assert share.generate_share_report(report)['template'] == 'classic'


def test_draft_reuse_preserves_custom_theme(report, tmp_path, monkeypatch):
    monkeypatch.setattr(share, '_share_dir', lambda: tmp_path)
    share._save_draft(report)
    captured = []
    monkeypatch.setattr(share, 'build_share', lambda data, **kwargs: captured.append(data) or {'share_url': 'https://daily.example.org/a'})
    theme = {'primary': '#123456', 'secondary': '#654321'}
    from types import SimpleNamespace
    from langchain_core.messages import HumanMessage
    request_id = 'custom-theme-consent'
    consent = '```template-consent\n' + json.dumps({'template': 'custom', 'request_id': request_id, 'credits': 5}) + '\n```'
    runtime = SimpleNamespace(state={'messages': [HumanMessage(consent)]})
    result = share.create_share_report_tool.func(json.dumps({'use_saved_draft': True, 'template': 'custom', 'custom_theme': theme, 'premium_confirmed': True, 'request_id': request_id}), runtime=runtime)
    assert 'error' not in json.loads(result)
    assert captured[0]['sections'] == report['sections']
    assert captured[0]['custom_theme'] == theme


def test_qr_changes_for_each_share(report):
    first = render_layout(report, 'classic', 'https://daily.example.org/share/one')
    second = render_layout(report, 'classic', 'https://daily.example.org/share/two')
    assert first != second
