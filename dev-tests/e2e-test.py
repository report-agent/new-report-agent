# -*- coding: utf-8 -*-
"""news-report-agent-web 前端联调验证脚本"""
import sys
from playwright.sync_api import sync_playwright

OUT = r"C:\code\AI\agent\e2e"
import os
os.makedirs(OUT, exist_ok=True)

errors = []

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))

    page.goto("http://localhost:5173", timeout=30000)
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(800)
    page.screenshot(path=OUT + r"\01-home.png")
    print("home title:", page.title())

    # 打开资讯列表
    page.locator(".cat-block").first.click()
    page.wait_for_timeout(400)
    page.screenshot(path=OUT + r"\02-list.png")

    # 打开资讯详情
    page.locator("#listPage .feed .nitem").first.click()
    page.wait_for_timeout(400)
    page.screenshot(path=OUT + r"\03-detail.png")
    page.locator("#detailPage .back").click()
    page.wait_for_timeout(300)
    page.locator("#listPage .back").click()
    page.wait_for_timeout(300)

    # 打开分享面板，选前3条，生成链接（真实调用后端）
    page.locator(".report-card").first.click()
    page.wait_for_timeout(400)
    page.screenshot(path=OUT + r"\04-report.png")
    page.locator(".sp-btn").first.click()
    page.wait_for_timeout(400)
    picks = page.locator(".pick-item")
    for i in range(min(3, picks.count())):
        picks.nth(i).click()
        page.wait_for_timeout(120)
    page.screenshot(path=OUT + r"\05-share-pick.png")
    page.locator("button.btn-primary", has_text="生成链接").click()
    # 等待后端生成（含截图，可能较慢）
    page.wait_for_selector(".sr-link", timeout=90000)
    page.wait_for_timeout(1000)
    page.screenshot(path=OUT + r"\06-share-result.png")
    link = page.locator(".sr-link").inner_text()
    print("share link:", link)

    # 关闭分享面板与日报页
    page.locator(".sh-close").click()
    page.wait_for_timeout(200)

    # 对话：发送一条消息（无有效 LLM key，应优雅报错）
    page.locator(".q-chip").first.click()
    page.wait_for_timeout(500)
    page.wait_for_timeout(6000)
    page.screenshot(path=OUT + r"\07-conversation.png")

    # 检查分享记录页
    page.locator(".session-home-nav button").click()
    page.wait_for_timeout(300)
    page.locator(".share-hero").click()
    page.wait_for_timeout(500)
    page.screenshot(path=OUT + r"\08-sharedata.png")

    browser.close()

print("CONSOLE ERRORS:", len(errors))
for e in errors[:10]:
    print(" -", e[:300])
print("E2E DONE")
