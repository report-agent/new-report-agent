"""Mock-only browser smoke: two clients share one task, no paid/live calls."""

import json
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect

BASE = "http://127.0.0.1:7100"
CONV = "offline-conversation"
THREAD = "offline-thread"
REQUEST = "a" * 32
state = {
    "status": "running",
    "submit_count": 0,
    "cancel_count": 0,
    "new_run": None,
    "snapshot_failure": False,
}


def old_run():
    return {
        "run_id": "original-run",
        "thread_id": THREAD,
        "status": state["status"],
        "metadata": {
            "chat_request_id": REQUEST,
            "conversation_id": CONV,
            "display_question": "offline cross-device",
        },
        "created_at": "2026-11-05T02:00:00+00:00",
    }


def progress_messages():
    messages = [
        {"type": "system", "id": REQUEST, "content": "runtime context"},
        {
            "type": "human",
            "id": REQUEST + "__user",
            "name": "user-input",
            "content": "offline cross-device",
        },
        {
            "type": "ai",
            "id": "search-ai",
            "content": "",
            "tool_calls": [
                {
                    "id": "search-call",
                    "name": "web_search",
                    "args": {"query": "offline policy"},
                }
            ],
        },
        {
            "type": "tool",
            "id": "search-result",
            "tool_call_id": "search-call",
            "name": "web_search",
            "content": json.dumps(
                {
                    "total_results": 1,
                    "results": [
                        {
                            "title": "Offline policy result",
                            "url": "https://example.test/policy",
                            "source_type": "web",
                        }
                    ],
                }
            ),
        },
    ]
    if state.get("report_answer"):
        messages.append({"type": "ai", "id": "report-answer", "content": state["report_answer"]})
    if state.get("clarification"):
        messages.extend([
            {"type": "ai", "id": "ask-ai", "content": "", "tool_calls": [{"id": "ask-call", "name": "ask_clarification", "args": {"question": "Which scope?"}}]},
            {"type": "tool", "id": "clarification:ask-call", "tool_call_id": "ask-call", "name": "ask_clarification", "content": "Which scope?", "artifact": {"human_input": {"question": "Which scope?", "context": "A report already exists.", "options": [{"label": "Reuse existing report", "value": "reuse-existing"}, {"label": "Choose a new topic", "value": "new-topic"}]}}},
        ])
    return messages



def route_api(route):
    req = route.request
    path = urlsplit(req.url).path
    if not path.startswith("/api/"):
        route.continue_()
        return
    body = {"code": 0, "data": []}
    status = 200
    if path.endswith("/auth/hzy/config"):
        body = {"data": {"enabled": False}}
    elif path == "/api/conversations":
        body = {
            "data": [
                {
                    "id": CONV,
                    "title": "offline cross-device",
                    "thread_id": THREAD,
                    "updated_at": "2026-11-05T10:00:00",
                }
            ]
        }
    elif path == f"/api/conversations/{CONV}/turns" and req.method == "GET":
        body = {
            "data": {
                "thread_id": THREAD,
                "before": None,
                "items": [
                    {
                        "id": REQUEST,
                        "question": "offline cross-device",
                        "status": state.get("history_status", "thinking"),
                        "answerText": state.get("report_answer", ""),
                        "share": None,
                        "steps": [],
                        "startedAt": 1793844000000,
                    }
                ],
            }
        }
    elif path.endswith("/credits/balance"):
        body = {"data": {"balance": 200}}
    elif path == "/api/threads":
        body = {"thread_id": req.post_data_json["thread_id"]}
    elif path.endswith("/chat-runs") and req.method == "POST":
        state["submit_count"] += 1
        payload = req.post_data_json
        state["last_question"] = payload["question"]
        thread = path.split("/")[3]
        state["new_run"] = {
            "run_id": "new-run",
            "thread_id": thread,
            "status": "success",
            "metadata": {
                "chat_request_id": payload["request_id"],
                "conversation_id": payload["conversation_id"],
                "display_question": payload["display"],
            },
            "created_at": "2026-11-05T02:00:00+00:00",
        }
        body = state["new_run"]
    elif path.endswith("/cancel"):
        state["cancel_count"] += 1
        state["status"] = "interrupted"
        status = 202
        body = {}
    elif "/chat-runs/" in path:
        body = old_run() if path.endswith("original-run") else state["new_run"]
    elif path.endswith("/runs"):
        body = (
            [old_run()]
            if f"/{THREAD}/" in path
            else ([state["new_run"]] if state["new_run"] else [])
        )
    elif path.endswith("/state"):
        if state.get("snapshot_failure"):
            route.fulfill(
                status=503,
                content_type="application/json",
                body='{"detail":"temporary snapshot failure"}',
            )
            return
        body = {
            "values": {"messages": progress_messages() if f"/{THREAD}/" in path else []}
        }
    elif path.endswith("/stream"):
        payload = (
            "event: values\ndata: "
            + json.dumps({"messages": progress_messages()})
            + "\n\n"
            if f"/{THREAD}/" in path
            else ": heartbeat\n\n"
        )
        route.fulfill(status=200, content_type="text/event-stream", body=payload)
        return
    elif "/subscription/options" in path:
        body = {"data": {"categories": [], "kinds": []}}
    elif path == "/api/reports/today":
        body = {"data": {"report_date": "2026-11-06", "subscription_enabled": False, "items": [{"key": "morning", "name": "morning report", "display_status": "updated"}]}}
    elif "/subscription/reports/today" in path:
        body = {"data": {"items": []}}
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    contexts = []
    pages = []
    errors = []
    for _ in range(2):
        context = browser.new_context(viewport={"width": 390, "height": 844})
        context.add_cookies([{"name": "csrf_token", "value": "offline", "url": BASE}])
        context.route("**/api/**", route_api)
        context.route(
            "**/users/**",
            lambda r: r.fulfill(
                status=200,
                content_type="application/json",
                body='{"access_token":"offline"}',
            ),
        )
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE)
        page.wait_for_load_state("networkidle")
        # Inspect the rendered page before selecting its existing assistant entry.
        expect(page.get_by_role("button", name="打开财经助手")).to_be_visible()
        page.get_by_role("button", name="打开财经助手").click()
        expect(page.get_by_text("offline cross-device", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="停止生成", exact=True)).to_be_visible()
        expect(page.locator(".step-item.done")).to_have_count(1)
        expect(page.locator(".step-query")).to_have_text("offline policy")
        page.locator(".step-results summary").click()
        expect(page.get_by_text("Offline policy result", exact=True)).to_be_visible()
        contexts.append(context)
        pages.append(page)
    assert state["submit_count"] == 0, "opening another device must not submit"
    pages[0].get_by_role("button", name="新建会话", exact=True).click()
    expect(pages[0].locator(".chat-welcome")).to_be_visible()
    assert state["cancel_count"] == 0, "new conversation only detaches observer"
    expect(pages[1].get_by_role("button", name="停止生成", exact=True)).to_be_visible()
    pages[1].get_by_role("button", name="停止生成", exact=True).click()
    expect(pages[1].locator(".status-text").last).to_have_text("已停止", timeout=15000)
    assert state["cancel_count"] == 1
    textarea = pages[0].get_by_role("textbox", name="向财经助手提问")
    textarea.fill("offline fresh question")
    state["snapshot_failure"] = True
    # Two synchronous click events exercise the pre-await double-send guard.
    pages[0].get_by_role("button", name="发送", exact=True).evaluate(
        "el => { el.click(); el.click() }"
    )
    expect(pages[0].locator(".status-text").last).to_have_text(
        "结果待同步", timeout=15000
    )
    expect(pages[0].get_by_role("button", name="恢复连接", exact=True)).to_be_visible()
    assert state["submit_count"] == 1
    state["snapshot_failure"] = False
    pages[0].get_by_role("button", name="恢复连接", exact=True).click()
    expect(pages[0].locator(".status-text").last).to_have_text("已完成", timeout=15000)
    assert state["submit_count"] == 1, state
    expect(
        pages[0].get_by_text(
            "本轮已结束，但未返回可展示的内容。可以换个更具体的问题。", exact=True
        )
    ).to_be_visible()
    # A cancellation acknowledgement arriving after a view switch must not
    # attach the original task to the newly created conversation.
    state["status"] = "running"
    late = browser.new_context(viewport={"width": 320, "height": 740})
    late.add_cookies([{"name": "csrf_token", "value": "offline", "url": BASE}])
    late.route("**/api/**", route_api)
    late.route(
        "**/users/**",
        lambda r: r.fulfill(
            status=200,
            content_type="application/json",
            body='{"access_token":"offline"}',
        ),
    )
    page = late.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(BASE)
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="打开财经助手").click()
    expect(page.get_by_role("button", name="停止生成", exact=True)).to_be_visible()
    page.evaluate("""() => {
      const realFetch = window.fetch;
      window.fetch = (url, init) => String(url).endsWith('/cancel')
        ? new Promise(resolve => { window.finishOfflineCancel = () => resolve(new Response(null, {status:202})); })
        : realFetch(url, init);
    }""")
    page.get_by_role("button", name="停止生成", exact=True).click()
    page.get_by_role("button", name="新建会话", exact=True).click()
    page.evaluate("window.finishOfflineCancel()")
    expect(page.locator(".chat-welcome")).to_be_visible()
    expect(page.get_by_role("button", name="停止生成", exact=True)).to_have_count(0)
    # Completed history written by the broken exact-id matcher must be repaired
    # once, with no new generation, rather than skipped because it says done.
    state["status"] = "success"
    state["history_status"] = "done"
    repaired = browser.new_context(viewport={"width": 390, "height": 844})
    repaired.add_cookies([{"name": "csrf_token", "value": "offline", "url": BASE}])
    repaired.route("**/api/**", route_api)
    repaired.route(
        "**/users/**",
        lambda r: r.fulfill(
            status=200,
            content_type="application/json",
            body='{"access_token":"offline"}',
        ),
    )
    page = repaired.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(BASE)
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="打开财经助手").click()
    expect(page.locator(".step-item.done")).to_have_count(1)
    page.locator(".research-panel > summary").click()
    expect(page.locator(".step-query")).to_have_text("offline policy")
    assert state["submit_count"] == 1
    expect(page.locator("aside.source-notice")).to_contain_text("互联网来源")
    expect(page.locator("aside.source-notice")).to_contain_text("未经独立核实")
    page.screenshot(path="backend/data/chat-progress-restored.png", full_page=True)
    assert not errors, errors
    pages[0].screenshot(path="backend/data/chat-sync-ui.png", full_page=True)
    # The deployed endpoint returns an envelope, never a bare report array.
    # A short operational answer previously crashed actionSuggests and exposed home.
    state["status"] = "success"
    state["history_status"] = "done"
    state["report_answer"] = "\u8ba2\u9605\u5df2\u8bbe\u7f6e"
    context = browser.new_context(viewport={"width": 390, "height": 844})
    context.add_cookies([{"name": "csrf_token", "value": "offline", "url": BASE}])
    context.route("**/api/**", route_api)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(BASE)
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="\u6253\u5f00\u8d22\u7ecf\u52a9\u624b").click()
    expect(page.locator(".sg-chip").first).to_contain_text("morning report")
    expect(page.locator("#conversationPage")).to_have_class("conversation-page show")
    page.get_by_role("button", name="\u8fd4\u56de\u8d22\u7ecf\u65e5\u62a5\u9996\u9875").click()
    page.get_by_role("button", name="\u6253\u5f00\u8d22\u7ecf\u52a9\u624b").click()
    expect(page.locator(".sg-chip").first).to_contain_text("morning report")
    assert not errors, errors
    # Native clarification ends with a tool message and no ordinary AI text.
    state["report_answer"] = ""
    state["clarification"] = True
    context = browser.new_context(viewport={"width": 390, "height": 844})
    context.add_cookies([{"name": "csrf_token", "value": "offline", "url": BASE}])
    context.route("**/api/**", route_api)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(BASE)
    page.wait_for_load_state("networkidle")
    page.get_by_role("button", name="打开财经助手").click()
    expect(page.locator(".session-answer-copy")).to_contain_text("Which scope?")
    expect(page.locator(".clarification-options button")).to_have_count(2)
    expect(page.locator(".status-text")).to_have_text("待你确认")
    before = state["submit_count"]
    page.reload()
    page.get_by_role("button", name="打开财经助手").click()
    expect(page.locator(".clarification-options button")).to_have_count(2)
    assert state["submit_count"] == before, "restoring a question must not generate"
    page.get_by_role("button", name="Reuse existing report", exact=True).click()
    page.wait_for_timeout(500)
    assert state["submit_count"] == before + 1
    assert state["last_question"] == "reuse-existing"
    assert not errors, errors
    browser.close()
print(
    "PASS: native split-message search progress/results, completed history repair, cross-device stop/detach and no duplicate submit"
)
