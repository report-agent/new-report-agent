"""Stage the second interaction revision for the separate frontend repository."""
from pathlib import Path
import re

WEB = Path('C:/code/AI/news-report-agent-web')
OUT = Path('C:/Users/<you>/.codex/visualizations/2026/10/28/01a181a8-4001-7833-85f8-752c84b16c4c/interaction-update')


def read(name):
    return (WEB/name).read_text(encoding='utf8')


def put(name, content):
    p=OUT/name
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(content,encoding='utf8')


client=read('src/api/client.ts')
client=client.replace('let threadId: string | null = null', "let threadId: string | null = null\nexport function getThreadId() { return threadId }\nexport function restoreThread(id: string | null) { threadId = id }")
client=client.replace('  template?: string\n  title: string', '  template?: string\n  request_id?: string\n  premium_confirmed?: boolean\n  title: string')
client=client.replace("  if (!resp.ok) throw new Error(`生成分享失败: HTTP ${resp.status}`)", """  if (!resp.ok) {
    const error = await resp.json().catch(() => ({}))
    if (resp.status === 402) throw new InsufficientCreditsError(error.detail?.balance ?? 0)
    throw new Error(error.detail?.message || error.detail || `生成分享失败: HTTP ${resp.status}`)
  }""")
client+='''
export interface ConversationSummary { id: string; title: string; thread_id: string; updated_at: string }
export async function fetchConversations(): Promise<ConversationSummary[]> {
  const r = await apiFetch('/api/conversations')
  if (!r.ok) throw new Error('对话记录加载失败')
  return (await r.json()).data
}
export async function fetchConversationTurns(id: string, before?: number) {
  const r = await apiFetch(`/api/conversations/${encodeURIComponent(id)}/turns?limit=10${before ? '&before=' + before : ''}`)
  if (!r.ok) throw new Error('历史内容加载失败')
  return (await r.json()).data as { thread_id: string; items: import('../store').ChatTurn[]; before: number | null }
}
export async function saveConversationTurn(id: string, thread: string | null, turn: import('../store').ChatTurn) {
  const r = await apiFetch(`/api/conversations/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify({ thread_id: thread || '', turn }) })
  if (!r.ok) throw new Error('历史记录暂未同步，已保存在本机')
}
export interface ReportContent { report: { title: string; summary?: string; date?: string; sections: ShareSection[] }; share: ShareResult }
export async function fetchReportContent(kind: string): Promise<ReportContent> {
  const r = await apiFetch(`/api/reports/${encodeURIComponent(kind)}/content`)
  if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(e.detail || '本期日报尚未发布') }
  return (await r.json()).data
}
'''
put('src/api/client.ts',client)
store=read('src/store.ts').replace('export interface ChatTurn {', 'export interface ChatTurn {\n  id?: string\n  history_id?: number')
store=store.replace("  shareBusy: false,", "  shareBusy: false,\n  shareReport: null as import('./api/client').ReportContent['report'] | null,\n  reportContent: null as import('./api/client').ReportContent | null,\n  reportLoading: false,")
put('src/store.ts',store)

put('src/conversationHistory.ts','''import { ref } from 'vue'
import { store, toast, type ChatTurn } from './store'
import { fetchConversations, fetchConversationTurns, saveConversationTurn, getThreadId, restoreThread, type ConversationSummary } from './api/client'

export const conversations = ref<ConversationSummary[]>([])
export const historyLoading = ref(false)
export const historyBefore = ref<number | null>(null)
export const conversationId = ref(crypto.randomUUID())
const CACHE = 'fin-conversation-v1'
let ready: Promise<void> | undefined
let syncWarning = false

export function cacheConversation() {
  try { localStorage.setItem(CACHE, JSON.stringify({ id: conversationId.value, thread: getThreadId(), turns: store.turns.slice(-20) })) } catch { /* Server remains authoritative if storage is unavailable. */ }
}
export async function persistTurn(turn: ChatTurn) {
  const id = conversationId.value
  turn.id ||= crypto.randomUUID()
  const snapshot = JSON.parse(JSON.stringify(turn)) as ChatTurn
  cacheConversation()
  try { await saveConversationTurn(id, getThreadId(), snapshot); syncWarning = false }
  catch (e) { if (!syncWarning) { toast(e instanceof Error ? e.message : '历史同步失败'); syncWarning = true } }
}
export async function refreshConversationList() { conversations.value = await fetchConversations() }
export async function selectConversation(id: string) {
  if (store.sending || historyLoading.value) return
  historyLoading.value = true
  try {
    const data = await fetchConversationTurns(id)
    conversationId.value = id
    restoreThread(data.thread_id || null)
    store.turns = data.items
    historyBefore.value = data.before
    cacheConversation()
  } finally { historyLoading.value = false }
}
export function initializeHistory() {
  if (!ready) ready = (async () => {
    let cached: { id: string; thread: string | null; turns: ChatTurn[] } | null = null
    try { cached = JSON.parse(localStorage.getItem(CACHE) || 'null') } catch { /* Fresh session. */ }
    if (cached?.id && Array.isArray(cached.turns)) {
      conversationId.value = cached.id; restoreThread(cached.thread); store.turns = cached.turns
      for (const turn of store.turns) if (turn.status === 'thinking' || turn.status === 'streaming') { turn.status = 'error'; turn.error = '上次生成已中断，可以继续提问' }
      // Retry locally cached writes before restoring the latest server page.
      for (const turn of store.turns) if (turn.id) await persistTurn(turn)
    }
    try {
      await refreshConversationList()
      const id = cached?.id && conversations.value.some(s => s.id === cached!.id) ? cached.id : conversations.value[0]?.id
      if (id) await selectConversation(id)
    } catch { if (!cached) toast('历史记录暂不可用，仍可开始新对话') }
  })()
  return ready
}
export async function loadOlderTurns() {
  if (!historyBefore.value || historyLoading.value) return
  historyLoading.value = true
  try {
    const data = await fetchConversationTurns(conversationId.value, historyBefore.value)
    const keys = new Set(store.turns.map(t => t.id))
    store.turns.unshift(...data.items.filter(t => !keys.has(t.id)))
    historyBefore.value = data.before
  } catch { toast('历史加载失败，请重试') }
  finally { historyLoading.value = false }
}
export function startConversation() {
  conversationId.value = crypto.randomUUID(); restoreThread(null); store.turns = []; historyBefore.value = null; cacheConversation()
}
''')

home=read('src/components/HomePage.vue')
home=home.replace('fetchTodayReports, fetchCategorySummary,', 'fetchTodayReports, fetchCategorySummary, fetchReportContent,')
home=home.replace("import { store }", "import { store, toast }")
a=home.index('function openReport(key: string)')
b=home.index('\nfunction openSubSheet()',a)
home=home[:a]+'''async function openReport(key: string) {
  store.currentReport = key
  store.reportContent = null
  store.sub.report = true
  store.reportLoading = true
  try { store.reportContent = await fetchReportContent(key) }
  catch (e) { toast(e instanceof Error ? e.message : '日报加载失败') }
  finally { store.reportLoading = false }
}
'''+home[b:]
home=home.replace('订阅记录</button>', '订阅记录 <UiIcon name="chevron" :size="14" /></button>').replace('分享记录</button>', '分享记录 <UiIcon name="chevron" :size="14" /></button>')
put('src/components/HomePage.vue',home)

sub=read('src/components/SubPages.vue').replace("import { store }", "import { store }")
sub=sub.replace("const reportObj =", '''function shareDailyReport() {
  if (!store.reportContent) return
  store.shareReport = store.reportContent.report
  store.shareResult = store.reportContent.share
  store.shareStep = 'result'
  store.shareOut = 'link'
  store.shareMask = true
}
const reportObj =''')
sub=sub.replace('<button class="sp-btn" @click="store.shareMask = true">','<button class="sp-btn" :disabled="!store.reportContent" @click="shareDailyReport">',1)
# Remove sharing from news details only.
a=sub.index('  <div id="detailPage"')
b=sub.index('    <div class="sp-body">',a)
sub=sub[:a]+re.sub(r'      <button class="sp-btn"[\s\S]*?</button>\n','',sub[a:b],count=1)+sub[b:]
a=sub.index('    <div class="sp-body">',sub.index('<div id="reportPage"'))
b=sub.index('\n  <!-- 产业链全景图子页 -->',a)
sub=sub[:a]+'''    <div class="sp-body report-reader">
      <div v-if="store.reportLoading" class="empty">正在加载本期日报…</div>
      <template v-else-if="store.reportContent">
        <article class="daily-article"><h1>{{ store.reportContent.report.title }}</h1><p class="daily-article-date">{{ store.reportContent.report.date }}</p><p class="daily-digest">{{ store.reportContent.report.summary }}</p>
          <section v-for="(section, si) in store.reportContent.report.sections" :key="si"><h2>{{ section.category }}</h2><div v-for="(item, ii) in section.items" :key="ii" class="daily-news-item"><h3>{{ item.title }}</h3><p>{{ item.summary }}</p><small>{{ item.source }} {{ item.publish_time }}</small></div></section>
        </article>
        <div class="report-share-bar"><button class="main-btn" @click="shareDailyReport">分享这期日报</button></div>
      </template>
      <div v-else class="empty">本期日报尚未发布，请稍后查看</div>
    </div>
  </div>
''' + sub[b:]
put('src/components/SubPages.vue',sub)

meta=read('src/data/shareTemplates.ts')
meta=meta.replace('export const templatePreview', "export const FREE_TEMPLATE_KEYS = ['classic', 'magazine', 'minimal']\nexport const templateCost = (key: string) => FREE_TEMPLATE_KEYS.includes(key) ? 0 : 5\nexport const templatePrice = (key: string) => templateCost(key) ? '5 积分 / 次' : '免费'\nexport const templatePreview")
put('src/data/shareTemplates.ts',meta)

sheets=read('src/components/Sheets.vue')
sheets=sheets.replace("import { store, toast }", "import { store, toast, refreshCredits }")
sheets=sheets.replace("import { cats } from '../utils'", "import { cats } from '../utils'\nimport { templateCost, templatePrice } from '../data/shareTemplates'")
sheets=sheets.replace("const outBtnText = computed(\n  () => ({ link: '生成链接', img: '生成图片', wechat: '发送给好友', moments: '去发朋友圈' })[store.shareOut],\n)", "const outBtnText = computed(() => `${store.shareBusy ? '生成中…' : '生成分享页'} · ${templatePrice(store.shareTpl)}`)\nconst paidConfirm = ref(false)\nfunction requestShare() { if (store.shareBusy) return; if (templateCost(store.shareTpl)) paidConfirm.value = true; else void doShare() }")
sheets=sheets.replace("  if (!store.sharePicks.size) {", "  if (store.shareBusy) return\n  paidConfirm.value = false\n  if (!store.shareReport && !store.sharePicks.size) {")
sheets=sheets.replace("  if (isLink || isImg) {", "  if (isLink || isImg || store.shareOut === 'wechat' || store.shareOut === 'moments') {")
sheets=sheets.replace('        title: `AI 金融资讯 · ${catName}`,\n        summary: picks.map((n) => n.title).join(\'；\'),\n        sections,', "        ...(store.shareReport || { title: `AI 金融资讯 · ${catName}`, summary: picks.map((n) => n.title).join('；'), sections }),")
sheets=sheets.replace('        template: store.shareTpl,', '        template: store.shareTpl,\n        premium_confirmed: templateCost(store.shareTpl) > 0,\n        request_id: crypto.randomUUID(),')
sheets=sheets.replace("      store.shareResult = result", "      await refreshCredits()\n      store.shareResult = result")
sheets=sheets.replace("    } finally {\n      store.shareBusy = false", "    } finally {\n      await refreshCredits()\n      store.shareBusy = false")
sheets=sheets.replace("  store.shareResult = null\n}", "  store.shareResult = null\n  store.shareReport = null\n}",1)
sheets=sheets.replace('@click="doShare"','@click="requestShare"')
sheets=sheets.replace('{{ t.name }}</div>', '{{ t.name }}<span class="template-price" :class="{ free: !templateCost(t.key) }">{{ templatePrice(t.key) }}</span></div>')
sheets=sheets.replace('        <div class="step-label"><i>1</i>', '        <p v-if="store.shareReport" class="daily-share-notice">使用当前日报的完整内容，选择模板即可分享。</p>\n        <div v-show="!store.shareReport" class="news-pick-section">\n        <div class="step-label"><i>1</i>',1)
sheets=sheets.replace('        <div class="step-label"><i>2</i>', '        </div>\n        <div class="step-label"><i>2</i>',1)
sheets=sheets.replace('<div class="sr-link" style="display:block">{{ store.shareResult.share_url }}</div>', '<a class="sr-link" :href="store.shareResult.share_url" target="_blank" rel="noopener" style="display:block">打开完整分享页 ↗</a>')
sheets=sheets.replace("      () => toast('✅ 链接已复制\\n' + store.shareResult!.share_url)", "      () => toast('链接已复制')")
sheets=sheets.replace("if (store.shareOut === 'link' && store.shareResult)", "if (store.shareResult && store.shareOut !== 'img')")
sheets=sheets.replace('  <!-- 积分确认蒙层 -->', '''  <div v-if="paidConfirm" class="mask show template-payment-mask"><div class="sheet payment-confirm"><h3>使用{{ tplObj?.name }}</h3><p>本次生成消耗 5 积分，失败会自动退还。每次生成单独计费。</p><div class="sheet-btns"><button class="btn-ghost" @click="paidConfirm = false">取消</button><button class="btn-primary" @click="doShare">确认并生成 · 5积分</button></div></div></div>
  <!-- 积分确认蒙层 -->'''.replace('\n+','\n'))
put('src/components/Sheets.vue',sheets)

chat=read('src/components/ConversationPage.vue').replace('onUnmounted, ref','onUnmounted, ref, watch')
chat=chat.replace('SHARE_TEMPLATES, templatePreview','SHARE_TEMPLATES, templatePreview, templateCost, templatePrice')
chat=chat.replace("import { store, toast }", "import { store, toast, refreshCredits }")
chat=chat.replace("import type { ChatTurn, ToolStep } from '../store'", "import type { ChatTurn, ToolStep } from '../store'\nimport { initializeHistory, persistTurn, cacheConversation, conversations, refreshConversationList, selectConversation, historyLoading, historyBefore, loadOlderTurns, startConversation } from '../conversationHistory'")
chat=chat.replace('function onBodyScroll() {','''async function olderHistory() {
  const el = bodyRef.value
  if (!el || !historyBefore.value || historyLoading.value) return
  const oldHeight = el.scrollHeight
  const oldTop = el.scrollTop
  await loadOlderTurns()
  await nextTick()
  el.scrollTop = oldTop + el.scrollHeight - oldHeight
}
const historyPanel = ref(false)
async function openHistory() { try { await refreshConversationList(); historyPanel.value = true } catch { toast('历史列表加载失败，请重试') } }
async function openSavedConversation(id: string) { await selectConversation(id); historyPanel.value = false; followOutput.value = true; void scrollBottom() }
const pendingTemplate = ref<TemplateOption | null>(null)
function chooseTemplate(opt: TemplateOption) { if (templateCost(opt.key)) pendingTemplate.value = opt; else generateTemplate(opt) }
function confirmPaidTemplate() { if (pendingTemplate.value) { const opt = pendingTemplate.value; pendingTemplate.value = null; generateTemplate(opt) } }
function generateTemplate(opt: TemplateOption) {
  send(`使用 ${opt.key}（${opt.name}）模板，复用已保存草稿（use_saved_draft: true），premium_confirmed: ${templateCost(opt.key) > 0}，request_id: ${crypto.randomUUID()}`, `使用「${opt.name}」${templateCost(opt.key) ? ' · 5积分' : ' · 免费'}`)
}
let cacheTimer: ReturnType<typeof setTimeout> | undefined
watch(() => store.turns, () => {
  clearTimeout(cacheTimer)
  cacheTimer = setTimeout(cacheConversation, 500)
}, { deep: true })
function onBodyScroll() {''')
chat=chat.replace("  if (followOutput.value) hasNewContent.value = false", "  if (followOutput.value) hasNewContent.value = false\n  if (el.scrollTop < 40 && !store.sending) void olderHistory()")
chat=chat.replace("  const q = (text ?? sessionInput.value).trim()", "  await initializeHistory()\n  const q = (text ?? sessionInput.value).trim()")
chat=chat.replace("  const turn: ChatTurn = {", "  const turn: ChatTurn = {\n    id: crypto.randomUUID(),")
chat=chat.replace("  store.sending = true\n  scrollBottom()", "  store.sending = true\n  void persistTurn(rTurn)\n  scrollBottom()")
chat=chat.replace("        scrollBottom()\n      })()", "        await persistTurn(rTurn)\n        await refreshCredits()\n        scrollBottom()\n      })()")
chat=chat.replace("      nowTick.value = Date.now()\n      scrollBottom()", "      nowTick.value = Date.now()\n      void persistTurn(rTurn)\n      void refreshCredits()\n      scrollBottom()")
chat=chat.replace("  resetThread()\n  store.turns = []", "  if (store.turns.length) void persistTurn(store.turns[store.turns.length - 1]!)\n  resetThread()\n  startConversation()")
chat=chat.replace("  window.addEventListener('conversation:ask', onAsk)", "  void initializeHistory().then(() => { followOutput.value = true; void scrollBottom() })\n  window.addEventListener('conversation:ask', onAsk)")
chat=chat.replace("  if (tickTimer) clearInterval(tickTimer)", "  if (tickTimer) clearInterval(tickTimer)\n  clearTimeout(cacheTimer)")
chat=chat.replace('      <button class="icon-button new-chat-button"', '      <button class="icon-button" aria-label="历史对话" :disabled="store.sending" @click="openHistory"><UiIcon name="history" /></button>\n      <button class="icon-button new-chat-button"')
chat=chat.replace('      <section v-if="!store.turns.length"', '      <button v-if="historyBefore || historyLoading" class="load-history" :disabled="historyLoading" @click="olderHistory">{{ historyLoading ? \'正在加载历史…\' : \'向上滑动，查看更早对话\' }}</button>\n      <section v-if="!store.turns.length"')
chat=chat.replace(':key="i" class="session-turn"', ':key="turn.id || i" class="session-turn"')
chat=chat.replace('@click="pickTemplate(opt)"','@click="chooseTemplate(opt)"').replace('@click="switchTemplate(opt)"','@click="chooseTemplate(opt)"')
chat=chat.replace('<span class="tpl-desc">{{ opt.desc }}</span>', '<span class="template-price" :class="{ free: !templateCost(opt.key) }">{{ templatePrice(opt.key) }}</span>')
chat=chat.replace('{{ opt.name }}\n                </button>', '{{ opt.name }} · {{ templatePrice(opt.key) }}\n                </button>')
chat=chat.replace('<b>{{ opt.name }}</b></button>', '<b>{{ opt.name }}</b><span class="template-price">{{ templatePrice(opt.key) }}</span></button>')
# Keep the eight-template flow explicit; custom is also charged and confirmed.
chat=chat.replace('function submitCustomTpl() {', 'function submitCustomTpl() {')
chat=chat.replace('    `我想自定义分享页风格：${desc}。请按这个描述用 custom 模板生成分享页，内容复用已保存的草稿，不要重新检索`,', '    `我想自定义分享页风格：${desc}。请用 custom 模板，premium_confirmed: true，复用已保存草稿`,')
chat=chat.replace('@click="submitCustomTpl">生成</button>', '@click="pendingTemplate = { key: \'custom\', name: \'自定义风格\', desc: tplCustomText }">生成 · 5积分</button>')
chat=chat.replace('@keydown.enter="submitCustomTpl"', '@keydown.enter.prevent="pendingTemplate = { key: \'custom\', name: \'自定义风格\', desc: tplCustomText }"')
chat=chat.replace('function confirmPaidTemplate() { if (pendingTemplate.value) { const opt = pendingTemplate.value; pendingTemplate.value = null; generateTemplate(opt) } }', 'function confirmPaidTemplate() { if (pendingTemplate.value) { const opt = pendingTemplate.value; pendingTemplate.value = null; if (opt.key === \'custom\') submitCustomTpl(); else generateTemplate(opt) } }')
chat=chat.replace('    <div class="session-composer">', '''    <div v-if="historyPanel" class="conversation-history-backdrop" @click.self="historyPanel = false"><aside class="conversation-history-panel"><header><h3>历史对话</h3><button class="icon-button" aria-label="关闭历史对话" @click="historyPanel = false">×</button></header><p v-if="!conversations.length">暂无历史对话</p><button v-for="session in conversations" :key="session.id" @click="openSavedConversation(session.id)"><b>{{ session.title }}</b><small>{{ session.updated_at.slice(0, 16).replace('T', ' ') }}</small></button></aside></div>
    <div v-if="pendingTemplate" class="mask show template-payment-mask"><div class="sheet payment-confirm"><h3>使用{{ pendingTemplate.name }}</h3><p>本次生成消耗 5 积分，生成失败会退还。每次生成单独计费。</p><div class="sheet-btns"><button class="btn-ghost" @click="pendingTemplate = null">取消</button><button class="btn-primary" @click="confirmPaidTemplate">确认并生成 · 5积分</button></div></div></div>
    <div class="session-composer">'''.replace('\n+','\n'))
put('src/components/ConversationPage.vue',chat)

app=read('src/App.vue')
app=app.replace('    viewportHeight.value = window.visualViewport?.height ?? window.innerHeight', '''    const measured = window.visualViewport?.height ?? window.innerHeight
    if (Math.abs(measured - viewportHeight.value) > 4) viewportHeight.value = measured''')
# Release focus before opening an overlay so keyboard resize settles without animating layout.
app=app.replace("watch(() => store.tab, async () => {", """watch(() => [store.shareMask, store.subMask, store.creditMask, store.subDoneMask], () => {
  if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
})
watch(() => store.tab, async () => {""")
put('src/App.vue',app)
icons=read('src/components/UiIcon.vue').replace("  menu:", "  history: 'M3 11a9 9 0 1 1 2 7M3 4v7h7m2-4v6l4 2',\n  menu:")
put('src/components/UiIcon.vue',icons)

css=read('src/assets/refinement.css')+'''
/* Interaction revision: explicit records, stable overlays, persistent conversations. */
.service-record{display:flex;align-items:center;gap:6px;min-height:40px;margin:4px 0 0;padding:8px 12px;background:#edf1ff;border:1px solid #dce4fc;border-radius:10px;color:#405ca4;font-size:13px;font-weight:600}.sharing .service-record{background:#f0ebfb;border-color:#e5ddf6;color:#6951a5}.service-icon{height:44px;width:40px}.service-header{align-items:center}.service-identity h2{line-height:24px}.feature{padding:16px}.mask{transition:opacity .16s ease;visibility:hidden;contain:layout}.mask.show{visibility:visible}.mask .sheet,.mask.show .sheet,.credit-card,.credit-mask.show .credit-card{transform:none!important;transition:none!important}.mask .sheet{overscroll-behavior:contain;scrollbar-gutter:stable;max-height:calc(var(--app-height,100dvh) - 40px);min-height:0}.template-payment-mask{z-index:100!important}.payment-confirm{width:100%;padding:24px}.payment-confirm p{font-size:14px;color:#5d6b85;line-height:24px;margin:12px 0 20px}.template-price{display:block;font-size:11px;line-height:20px;color:#7251b3;margin-top:4px;font-weight:600}.template-price.free{color:#2c826c}.daily-share-notice{padding:12px 0;font-size:14px;line-height:22px;color:#5d6b85}.daily-article{padding:24px 20px}.daily-article h1{font-size:24px;line-height:34px}.daily-article-date{font-size:12px;color:#7b88a0;margin:10px 0}.daily-digest{background:#eaf0ff;border-radius:16px;padding:16px;line-height:24px;color:#52627e}.daily-article h2{font-size:18px;margin:24px 0 14px;color:#5966ae}.daily-news-item{margin:16px 0 24px}.daily-news-item h3{font-size:16px;line-height:26px}.daily-news-item p{font-size:14px;line-height:25px;margin:8px 0;color:#52627e}.daily-news-item small{font-size:11px;color:#7b88a0}.report-share-bar{padding:12px 20px calc(16px + env(safe-area-inset-bottom));position:sticky;bottom:0;background:#f5f4ffed}.report-share-bar button{width:100%;min-height:44px}.report-reader{scrollbar-gutter:stable}#conversationPage .load-history{display:block;margin:0 auto 16px;padding:12px;border:0;background:transparent;color:#6678a0;font-size:12px}.conversation-history-backdrop{position:absolute;inset:0;background:#26385855;z-index:10;display:flex;justify-content:flex-end}.conversation-history-panel{width:min(86%,360px);background:#f8f9ff;height:100%;overflow:auto;padding:20px 16px}.conversation-history-panel header{display:flex;align-items:center;justify-content:space-between;margin-bottom:20px}.conversation-history-panel>button{display:block;width:100%;padding:14px;background:white;border:1px solid #e4e8f5;border-radius:12px;margin:10px 0;text-align:left;color:#34496e}.conversation-history-panel b{display:block;font-size:14px;line-height:22px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.conversation-history-panel small{display:block;font-size:11px;color:#7b88a0;margin-top:6px}
'''
put('src/assets/refinement.css',css)
print(OUT)
