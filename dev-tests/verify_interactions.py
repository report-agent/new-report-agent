"""Browser regression of the seven requested interaction changes."""
import json
import os
import uuid
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path('C:/Users/<you>/.codex/visualizations/2026/10/28/01a181a8-4001-7833-85f8-752c84b16c4c/interaction-update')
MODULE = "performance.getEntriesByType('resource').map(r=>r.name).find(n=>n.includes('/src/store.ts'))"


def cleanup_session(session_id):
    from sqlalchemy import delete
    from prism_ext import conversations, ingest
    with ingest._get_session() as db:
        db.execute(delete(conversations.ConversationTurn).where(conversations.ConversationTurn.conversation_id == session_id))
        db.execute(delete(conversations.Conversation).where(conversations.Conversation.id == session_id))
        db.commit()


if OUT.joinpath('qa-session.json').exists():
    cleanup_session(json.loads(OUT.joinpath('qa-session.json').read_text())['id'])


def state(page, code, argument=None):
    return page.evaluate(f"async arg => {{ const {{store}} = await import({MODULE}); {code} }}", argument)


with sync_playwright() as driver:
    browser = driver.chromium.launch(executable_path='C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', headless=True)
    context = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto('http://127.0.0.1:7100/')
    page.wait_for_load_state('networkidle')
    page.screenshot(path=str(OUT/'home-interactions.png'))
    for record in ['订阅记录', '分享记录']:
        box = page.get_by_role('button', name=record, exact=False).first.bounding_box()
        assert box['height'] >= 44, (record, box)
    assert page.locator('.bottom-nav').count() == 0
    for width, height in [(320, 640), (390, 844), (430, 932), (768, 1024)]:
        page.set_viewport_size({'width': width, 'height': height})
        before = page.locator('.service-header').first.bounding_box()
        page.locator('.subscription .service-cta').click()
        page.wait_for_timeout(200)
        after = page.locator('.service-header').first.bounding_box()
        assert abs(after['x']-before['x']) < 1 and abs(after['y']-before['y']) < 1
        sheet = page.locator('.mask.show .sheet').bounding_box()
        assert sheet['y'] >= 0 and sheet['y'] + sheet['height'] <= height + 1
        page.locator('.mask.show').get_by_role('button', name='取消', exact=True).click()
        page.wait_for_timeout(200)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.set_viewport_size({'width': 390, 'height': 844})
    page.locator('.daily-row').first.click()
    page.wait_for_selector('.daily-article h1')
    assert page.locator('#reportPage').is_visible()
    assert len(context.pages) == 1
    page.get_by_role('button', name='分享这期日报', exact=True).click()
    page.wait_for_selector('.mask.show .sr-link')
    assert page.locator('.mask.show .sr-link').get_attribute('href').startswith('http')
    page.screenshot(path=str(OUT/'daily-share.png'))
    page.locator('.mask.show').get_by_role('button', name='重新选择', exact=True).click()
    assert page.locator('.mask.show .tpl').count() == 8
    assert page.locator('.mask.show .template-price.free').count() == 3
    page.locator('.mask.show .tpl').nth(1).click()
    requests = []
    page.on('request', lambda request: requests.append(request.url) if request.url.endswith('/api/share/generate') else None)
    page.locator('.mask.show .sh-foot-btns .btn-primary:visible').click()
    assert page.locator('.template-payment-mask').is_visible()
    assert not requests, 'premium generation sent before confirmation'
    page.locator('.template-payment-mask').get_by_role('button', name='取消', exact=True).click()
    page.locator('.mask.show .tpl').first.click()
    page.locator('.mask.show .sh-foot-btns .btn-primary:visible').click()
    page.wait_for_selector('.mask.show .sr-link', timeout=60000)
    image = page.locator('.mask.show img[alt="分享截图"]')
    assert '/share/' not in image.get_attribute('src').split('://', 1)[-1].split('/', 1)[0]
    assert 'financial-daily/share/' in image.get_attribute('src'), 'image did not use OBS'
    state(page, 'store.shareMask=false; store.sub.report=false; store.sub.detail=true; store.currentNews={title:"详情验证",cat:"macro",src:"开发验证",sum:"摘要",body:["正文"],time:""}')
    assert page.locator('#detailPage button.sp-btn').count() == 0
    state(page, 'store.sub.detail=false')

    # Persist >2 pages through the actual API, then verify newest-window restore.
    session_id = uuid.uuid4().hex
    OUT.joinpath('qa-session.json').write_text(json.dumps({'id': session_id}), encoding='utf8')
    page.evaluate("""async id => {
      const api = await import(performance.getEntriesByType('resource').map(r=>r.name).find(n=>n.includes('/src/api/client.ts')));
      for(let i=0;i<23;i++) await api.saveConversationTurn(id,'qa-history-thread',{id:'qa-'+i,question:'历史问题 '+i,answerText:'历史回答 '+i,status:'done',steps:[],share:null,startedAt:Date.now()});
      localStorage.removeItem('fin-conversation-v1');
    }""", session_id)
    page.reload()
    page.wait_for_load_state('networkidle')
    page.get_by_role('button', name='打开财经助手', exact=True).click()
    page.wait_for_function('document.querySelectorAll(".session-turn").length === 10')
    assert '历史问题 22' in page.locator('.session-turn').last.inner_text()
    body = page.locator('.session-body')
    assert body.evaluate('el=>el.scrollHeight-el.clientHeight-el.scrollTop<10')
    body.evaluate('el=>{el.scrollTop=0;el.dispatchEvent(new Event("scroll"))}')
    page.wait_for_function('document.querySelectorAll(".session-turn").length === 20')
    page.wait_for_timeout(100)
    assert body.evaluate('el=>el.scrollTop>100'), 'history prepend jumped to top'
    page.screenshot(path=str(OUT/'history-paging.png'))
    page.reload()
    page.wait_for_load_state('networkidle')
    page.get_by_role('button', name='打开财经助手', exact=True).click()
    page.wait_for_function('document.querySelectorAll(".session-turn").length === 10')
    assert '历史问题 22' in page.locator('.session-turn').last.inner_text()
    page.get_by_role('button', name='历史对话', exact=True).click()
    page.wait_for_selector('.conversation-history-panel')
    assert page.locator('.conversation-history-panel').is_visible()
    assert '历史问题 0' in page.locator('.conversation-history-panel').inner_text()
    assert not errors, errors
    print(json.dumps({'result': 'PASS', 'checks': ['44px record targets', '4 mobile/tablet widths', 'overlay layout stability', 'daily report reader', 'daily report sharing', 'no share in article details', '3 free / 5 paid templates', 'paid generation confirmation', 'actual free generation + OBS', '23-turn server history', '10-turn latest window', 'scroll prepend anchor', 'reload restore', 'history selector'], 'page_errors': errors}, ensure_ascii=False))
    browser.close()

# Clean up only records created by this probe.
cleanup_session(session_id)
OUT.joinpath('qa-session.json').unlink(missing_ok=True)
