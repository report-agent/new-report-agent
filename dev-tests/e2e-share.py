# -*- coding: utf-8 -*-
"""聚焦验证分享生成链路"""
import os, sys
from playwright.sync_api import sync_playwright

OUT = r"C:\code\AI\agent\e2e"
os.makedirs(OUT, exist_ok=True)
logs = []

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.on("console", lambda m: logs.append(f"[{m.type}] {m.text}"))
    page.on("pageerror", lambda e: logs.append(f"[pageerror] {e}"))
    page.on("response", lambda r: logs.append(f"[resp {r.status}] {r.url}") if "/api/" in r.url else None)

    page.goto("http://localhost:5173", timeout=30000)
    page.wait_for_load_state("networkidle")

    page.locator(".report-card").first.click()
    page.wait_for_timeout(400)
    page.locator("#reportPage .sp-btn").first.click()
    page.wait_for_timeout(400)
    picks = page.locator(".pick-item")
    for i in range(min(3, picks.count())):
        picks.nth(i).click()
        page.wait_for_timeout(100)
    page.locator("button.btn-primary", has_text="生成链接").click()
    try:
        page.wait_for_selector(".sr-link", state="visible", timeout=60000)
        page.wait_for_timeout(1500)
        page.screenshot(path=OUT + r"\06-share-result.png")
        print("SHARE LINK:", page.locator(".sr-link").inner_text())
        img = page.locator(".sh-body .sr-preview + div img, .mask.show img").first
        print("IMG VISIBLE:", img.is_visible() if img.count() else "no img")
    except Exception as e:
        page.screenshot(path=OUT + r"\06-share-fail.png")
        print("FAILED:", type(e).__name__)
        # 看看 toast 或状态
        t = page.locator("#toast.show")
        if t.count():
            print("TOAST:", t.inner_text())
    browser.close()

print("--- console/network log ---")
for l in logs[-25:]:
    print(l[:250])
print("DONE")
