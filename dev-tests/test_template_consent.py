"""Paid conversation tools require consent from the current human turn."""
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from prism_ext import share


def consent(template='dark', request_id='consent-request-1'):
    return '```template-consent\n' + json.dumps({
        'template': template, 'request_id': request_id, 'credits': 5,
    }) + '\n```'


def report(**kwargs):
    return dict(template='dark', premium_confirmed=True,
                request_id='consent-request-1', sections=[], **kwargs)


@pytest.mark.parametrize('messages', [
    [],
    [HumanMessage('用暗夜终端')],
    [HumanMessage(consent()), HumanMessage('再生成一份')],
    [HumanMessage('使用经典蓝白'), AIMessage(consent())],
    [HumanMessage(consent(template='navy'))],
    [HumanMessage(consent(request_id='another-request'))],
    [HumanMessage('```template-consent\n[]\n```')],
    [HumanMessage('```template-consent\nnot json\n```')],
])
def test_unconfirmed_paid_tool_cannot_generate_or_charge(monkeypatch, messages):
    calls = []
    monkeypatch.setattr(share, 'build_share', lambda *a, **k: calls.append(a))
    result = json.loads(share.create_share_report_tool.func(
        json.dumps(report()), runtime=SimpleNamespace(state={'messages': messages}),
    ))
    assert result['error'] == 'template_confirmation_required'
    assert calls == []


def test_matching_current_consent_and_rich_content():
    state = {'messages': [HumanMessage(content=[{'type': 'text', 'text': consent()}])]}
    assert share._has_template_consent(report(), SimpleNamespace(state=state))
    assert not share._has_template_consent(report(), None)


def test_tool_runtime_injected_by_graph_and_not_model_controlled(monkeypatch):
    calls = []
    monkeypatch.setattr(share, 'build_share', lambda data, **kw: calls.append(data) or {'share_url': '/share/test'})
    graph = StateGraph(MessagesState)
    graph.add_node('tools', ToolNode([share.create_share_report_tool]))
    graph.set_entry_point('tools')
    graph.add_edge('tools', END)
    app = graph.compile()
    messages = [HumanMessage(consent()), AIMessage(content='', tool_calls=[{
        'name': 'create_share_report', 'args': {'report_json': json.dumps(report())}, 'id': 'consent-tool',
    }])]
    result = app.invoke({'messages': messages})
    assert 'error' not in json.loads(result['messages'][-1].content)
    assert len(calls) == 1
    assert 'runtime' not in share.create_share_report_tool.tool_call_schema.model_json_schema()['properties']


def test_saved_draft_cannot_reuse_old_payment_authorization(monkeypatch):
    monkeypatch.setattr(share, '_load_draft', lambda: report())
    result = json.loads(share.create_share_report_tool.func(json.dumps({'use_saved_draft': True, 'template': 'dark'})))
    assert result['error'] == 'template_confirmation_required'


def test_rewrite_scope_is_explicit_in_prompt_and_source_skill():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    source = (root/'skills/public/financial-daily/SKILL.md').read_text(encoding='utf-8')
    prompt = (root/'backend/packages/harness/deerflow/agents/lead_agent/prompt.py').read_text(encoding='utf-8')
    assert '朋友圈文案改写' in prompt
    assert '已有日报的文案改写' in source
    assert all('template-consent' in text for text in (source, prompt))
