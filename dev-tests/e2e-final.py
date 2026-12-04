# -*- coding: utf-8 -*-
"""最终验证：首页 + 分享流程 + 分享页公开访问 + 对话降级"""
import os
from playwright.sync_api import sync_playwright

OUT = r"C:\code\AI\agent\e2e"
os.makedirs(OUT, exist_ok=True)
logs = []

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.on("pageerror", lambda e: logs.append(f"[pageerror] {e}"))
    page.on("console", lambda m: logs.append(f"[{m.type}] {m.text}") if m.type == "error" else None)

    # 1. 首页
    page.goto("http://localhost:5173", timeout=30000)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(600)
    page.screenshot(path=OUT + r"\f01-home.png")

    # 2. 分享流程：日报页 → 分享 → 选 3 条 → 生成链接
    page.locator(".report-card").first.click()
    page.wait_for_timeout(400)
    page.locator("#reportPage .sp-btn").first.click()
    page.wait_for_timeout(400)
    picks = page.locator(".pick-item")
    for i in range(min(3, picks.count())):
        picks.nth(i).click()
        page.wait_for_timeout(100)
    page.locator("button.btn-primary", has_text="生成链接").click()
    page.wait_for_selector(".sr-link", state="visible", timeout=60000)
    link = page.locator(".sr-link").inner_text().strip()
    print("SHARE LINK:", link)
    # 等截图加载
    page.wait_for_timeout(3000)
    page.screenshot(path=OUT + r"\f02-share-result.png")
    img_ok = page.evaluate(
        """() => { const img = document.querySelector('.mask.show img'); return img ? (img.complete && img.naturalWidth > 0) : false }"""
    )
    print("RESULT IMG LOADED:", img_ok)

    # 3. 分享页公开访问（无登录态浏览器上下文）
    sid = link.rstrip("/").split("/")[-1]
    ctx2 = browser.new_context()
    p2 = ctx2.new_page()
    p2.goto(f"http://localhost:5173/share/{sid}", timeout=30000)
    p2.wait_for_load_state("networkidle")
    p2.wait_for_timeout(400)
    p2.screenshot(path=OUT + r"\f03-share-page.png")
    print("share page h1:", p2.locator("h1").first.inner_text())

    # 4. 对话降级（无 LLM key）
    page.locator(".sh-close").click()
    page.wait_for_timeout(300)
    page.locator("#reportPage .back").click()
    page.wait_for_timeout(400)
    page.locator(".q-chip").first.click()
    page.wait_for_timeout(500)
    page.wait_for_timeout(25000)
    page.screenshot(path=OUT + r"\f04-conversation.png")
    n_answers = page.locator(".session-answer").count()
    print("conversation turns rendered:", n_answers)

    browser.close()

print("errors:", logs[:8] if logs else "none")
print("DONE")
