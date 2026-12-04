"""DeerFlow 网关包装服务：在 deer-flow Gateway 之上叠加财经日报分享路由。

用法（替代直接启动 app.gateway.app）：
    uvicorn prism_ext.server:app --host 127.0.0.1 --port 8001

新增路由：
    GET  /share/{share_id}        -> 分享页 HTML（可直接作为分享链接打开）
    GET  /share/{share_id}.png    -> 分享页截图
    POST /api/share/generate      -> REST 方式生成分享页 + 截图（对话之外的 API 入口）
    GET  /api/share/list          -> 最近生成的分享列表
"""

from __future__ import annotations

import os

# 在任何会触发 app 配置解析（create_app -> get_app_config -> resolve_env_variables）
# 的导入之前，先把 backend/.env 加载进环境变量。
# 否则用 `uvicorn prism_ext.server:app` 直接加载本模块时，app.gateway.app 的
# create_app() 会早于 hc_agent_client / auth.config 里的 load_dotenv 执行，
# 导致 ${DEEPSEEK_API_KEY} 等变量缺失、启动即抛 ValueError 退出（前端表现为
# Vite 代理 ECONNREFUSED 127.0.0.1:8001）。
try:
    from dotenv import load_dotenv

    load_dotenv(os.getenv("DEER_FLOW_ENV_FILE") or None)
except Exception:  # noqa: BLE001 - dotenv 缺失时退化为仅读系统环境变量
    pass

if not os.getenv("GATEWAY_USER_REPOSITORY", "").strip():
    os.environ["GATEWAY_USER_REPOSITORY"] = "prism_ext.user_repository:MySQLUserRepository"

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel
from starlette.middleware.gzip import GZipMiddleware

import app.gateway.auth_middleware as _auth_mw
import app.gateway.csrf_middleware as _csrf_mw
from app.gateway.app import app  # deer-flow Gateway 应用（底座）
from app.gateway.deps import get_optional_user_from_request
from prism_ext import category_report as category_mod
from prism_ext import conversations
from prism_ext import credits as credits_mod
from prism_ext import daily_report as daily_report_mod
from prism_ext import hzy as hzy_mod  # noqa: F401  -- 副作用导入：注册内部平台登录路由（HZY 开关见 .env）
from prism_ext import ingest as ingest_mod
from prism_ext import report_config as report_config_mod
from prism_ext import share as share_mod
from prism_ext import subscription as subscription_mod
from prism_ext import wechat_share as wechat_share_mod
from prism_ext.chat_runs import router as chat_router


# SSE/JSON 响应 gzip 压缩：values 快照体积大（MB 级），压缩后带宽下降约 80-90%。
# 注意：SSE 流式端点必须排除在压缩之外——DEFLATE 会扣住流尾部字节，
# 导致客户端收不到流结束信号、界面卡在最后一帧。
class _GZipExceptSSE(GZipMiddleware):
    async def __call__(self, scope, receive, send):  # type: ignore[override]
        path = str(scope.get("path", ""))
        # Existing-run observation must remain unbuffered, just like creation.
        if scope.get("type") == "http" and path.startswith("/api/") and \
                "/runs/" in path and path.endswith(("/stream", "/join")):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app.add_middleware(_GZipExceptSSE, minimum_size=1024)

# 分享页和 App 推送短链必须公开可访问：
# 将 /share/、/pushadd/ 前缀并入网关鉴权中间件的公共路径白名单。
_auth_mw._PUBLIC_PATH_PREFIXES = frozenset(set(_auth_mw._PUBLIC_PATH_PREFIXES) | {"/share/", "/pushadd/"})
# 匿名微信访客没有项目 CSRF Cookie；此接口以一次性 code + 签名 state 校验授权来源。
_csrf_mw._CSRF_EXEMPT_EXACT_PATHS = frozenset(set(_csrf_mw._CSRF_EXEMPT_EXACT_PATHS) | {"/share/wechat/callback"})

logger = logging.getLogger(__name__)
app.include_router(chat_router)

_SAFE_ID = __import__("re").compile(r"^[a-f0-9]{8,32}$")


class ShareReportRequest(BaseModel):
    title: str = "财经日报"
    date: str | None = None
    summary: str | None = None
    template: str | None = None  # classic/dark/magazine/minimal/violet/green/navy/crimson/custom
    custom_theme: dict | None = None  # template=custom 时生效: {"primary":"#hex","secondary":"#hex","dark":false}
    sections: list[dict]
    request_id: str | None = None
    premium_confirmed: bool = False


class ShareUnlockRequest(BaseModel):
    mode: str  # single=本条当日解锁；day=当日全部记录不限次


def _share_path(share_id: str, suffix: str) -> Path:
    if not _SAFE_ID.match(share_id):
        raise HTTPException(status_code=404, detail="Share not found")
    path = share_mod._share_dir() / f"{share_id}{suffix}"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Share not found")
    return path


def _request_owner(request: Request) -> str:
    user = getattr(request.state, 'user', None)
    owner_user_id = str(getattr(user, 'id', '') or '')
    if not owner_user_id:
        raise HTTPException(status_code=401, detail='请先登录')
    return owner_user_id


@app.get("/share/{share_id}.png", include_in_schema=False)
def share_image(share_id: str) -> FileResponse:
    # 注意：必须先于 /share/{share_id} 注册，否则 .png 后缀会被 share_id 吞掉
    return FileResponse(_share_path(share_id, ".png"), media_type="image/png")


@app.get("/share/{share_id}/wechat-auth", include_in_schema=False)
def share_wechat_auth(share_id: str) -> RedirectResponse:
    try:
        url = wechat_share_mod.build_authorization_url(share_id)
    except LookupError:
        raise HTTPException(status_code=404, detail='分享不存在') from None
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return RedirectResponse(url, headers={'Cache-Control': 'no-store'})


class WechatCallbackRequest(BaseModel):
    code: str = ''
    state: str = ''


def _complete_wechat_callback(code: str, state: str) -> dict:
    try:
        return wechat_share_mod.complete_wechat_auth(code, state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except LookupError:
        raise HTTPException(status_code=404, detail='分享不存在') from None
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


def _set_share_visitor_cookie(response: Response, request: Request, visitor_id: int, share_id: str) -> None:
    # Cookie Path 必须跟公网回跳地址一致，不能受内部 SHARE_BASE_URL 影响而重复授权。
    public_path = urlparse(wechat_share_mod.public_share_url(share_id)).path
    cookie_path = public_path.rsplit('/', 1)[0] or '/share'
    forwarded_proto = request.headers.get('x-forwarded-proto', request.url.scheme).split(',', 1)[0].strip()
    response.set_cookie(
        'fin_share_visitor', wechat_share_mod.issue_visitor_cookie(visitor_id),
        max_age=30 * 86400, path=cookie_path, httponly=True, samesite='lax', secure=forwarded_proto == 'https',
    )


@app.post("/share/wechat/callback", include_in_schema=False)
def share_wechat_callback_post(req: WechatCallbackRequest, request: Request, response: Response) -> dict:
    """当前分享页使用的公开回调：只保存微信访客资料，不进入项目登录。"""
    result = _complete_wechat_callback(req.code, req.state)
    response.headers['Cache-Control'] = 'no-store'
    if result.get('snapshot'):
        return {'code': 0, 'data': {'share_id': result['share_id'], 'snapshot': True}}
    _set_share_visitor_cookie(response, request, result['visitor'].id, result['share_id'])
    return {'code': 0, 'data': {'share_id': result['share_id']}}


@app.get("/share/wechat/callback", include_in_schema=False)
def share_wechat_callback(request: Request, code: str = '', state: str = '') -> RedirectResponse:
    """兼容修改前已发出、仍在有效期内的授权链接。"""
    result = _complete_wechat_callback(code, state)
    share_id = result['share_id']
    share_url = wechat_share_mod.public_share_url(share_id)
    if result.get('snapshot'):
        return RedirectResponse(f'{share_url}?snapshot=1', headers={'Cache-Control': 'no-store'})
    response = RedirectResponse(f'{share_url}?authorized=1', headers={'Cache-Control': 'no-store'})
    _set_share_visitor_cookie(response, request, result['visitor'].id, share_id)
    return response


# 授权引导只包含静态 DOM/CSS，分享 ID 从当前地址读取；普通未授权访问和快照模式共用。
_WECHAT_AUTH_GUIDE_SCRIPT = '''<script>
(() => {
  window.finShowWechatAuthGuide = () => {
    if (document.getElementById('fin-wechat-auth-guide')) return;
    const style = document.createElement('style');
    style.textContent = `
      body.fin-wechat-auth-visible { padding-bottom: 178px; }
      #fin-wechat-auth-guide {
        position:fixed;z-index:9998;left:0;right:0;bottom:0;
        padding:76px 20px calc(18px + env(safe-area-inset-bottom));
        background:linear-gradient(180deg,rgba(255,255,255,0) 0%,rgba(255,255,255,.94) 38%,#fff 62%);
        text-align:center;pointer-events:none;
        font-family:Manrope,'Microsoft YaHei',sans-serif;color:#263858;
      }
      #fin-wechat-auth-guide .fin-auth-content { max-width:360px;margin:0 auto;pointer-events:auto; }
      #fin-wechat-auth-guide .fin-auth-chevron { width:22px;height:22px;margin:0 auto 8px;color:#6b7d93; }
      #fin-wechat-auth-guide .fin-auth-title { margin:0;font-size:17px;line-height:26px;font-weight:650; }
      #fin-wechat-auth-guide .fin-auth-subtitle { margin:2px 0 14px;font-size:14px;line-height:22px;color:#455b79; }
      #fin-wechat-auth-guide .fin-auth-button {
        display:inline-flex;align-items:center;justify-content:center;
        min-width:152px;height:46px;padding:0 28px;border:0;border-radius:24px;
        background:#19385f;color:#fff;font-size:16px;font-weight:600;
        box-shadow:0 6px 16px rgba(25,56,95,.18);cursor:pointer;
      }
      #fin-wechat-auth-guide .fin-auth-button:active { transform:translateY(1px);background:#102b4d; }
      #fin-wechat-auth-toast {
        position:fixed;z-index:10001;left:50%;top:42%;max-width:calc(100vw - 48px);
        padding:11px 18px;border-radius:10px;background:rgba(20,28,40,.82);color:#fff;
        font:14px/22px Manrope,'Microsoft YaHei',sans-serif;text-align:center;white-space:nowrap;
        pointer-events:none;opacity:0;visibility:hidden;transform:translate(-50%,-8px);
        transition:opacity .18s ease,transform .18s ease,visibility .18s;
      }
      #fin-wechat-auth-toast.fin-auth-toast-visible { opacity:1;visibility:visible;transform:translate(-50%,0); }
    `;
    document.head.appendChild(style);
    const guide = document.createElement('div');
    guide.id = 'fin-wechat-auth-guide';
    guide.setAttribute('role', 'dialog');
    guide.setAttribute('aria-label', '微信授权查看完整内容');
    const content = document.createElement('div');
    content.className = 'fin-auth-content';
    content.innerHTML = '<div class="fin-auth-chevron" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">'
      + '<path d="m6 9 6 6 6-6"/></svg></div>'
      + '<p class="fin-auth-title">为了获得更好的浏览体验</p>'
      + '<p class="fin-auth-subtitle">请先进行授权</p>'
      + '<button class="fin-auth-button" type="button">去授权</button>';
    guide.appendChild(content);
    document.body.appendChild(guide);
    const toast = document.createElement('div');
    toast.id = 'fin-wechat-auth-toast';
    toast.setAttribute('role', 'status');
    toast.setAttribute('aria-live', 'polite');
    toast.textContent = '授权后即可查看完整资讯';
    document.body.appendChild(toast);
    document.body.classList.add('fin-wechat-auth-visible');
    document.documentElement.style.overflow = 'hidden';
    document.body.style.overflow = 'hidden';
    window.scrollTo(0, 0);
    let toastTimer;
    const showAuthToast = () => {
      toast.classList.add('fin-auth-toast-visible');
      window.clearTimeout(toastTimer);
      toastTimer = window.setTimeout(() => toast.classList.remove('fin-auth-toast-visible'), 1800);
    };
    const blockScroll = event => {
      if (event.cancelable) event.preventDefault();
      window.scrollTo(0, 0);
      showAuthToast();
    };
    document.addEventListener('wheel', blockScroll, {passive: false, capture: true});
    document.addEventListener('touchmove', blockScroll, {passive: false, capture: true});
    document.addEventListener('keydown', event => {
      if (['ArrowDown', 'PageDown', 'End', ' '].includes(event.key)) blockScroll(event);
    }, {capture: true});
    window.addEventListener('scroll', () => {
      if (window.scrollY !== 0) {
        window.scrollTo(0, 0);
        showAuthToast();
      }
    }, {passive: true});
    document.addEventListener('click', event => {
      const link = event.target instanceof Element ? event.target.closest('a[href*="/article/"]') : null;
      if (!link) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      showAuthToast();
    }, true);
    content.querySelector('.fin-auth-button').addEventListener('click', () => {
      const sharePath = window.location.pathname.match(/^(.*\\/share\\/[^/]+)/);
      if (sharePath) window.location.assign(sharePath[1] + '/wechat-auth');
    });
  };
  if (new URLSearchParams(window.location.search).get('snapshot') === '1') {
    window.finShowWechatAuthGuide();
  }
})();
</script>'''


# 非微信环境只显示全屏复制引导，不拼接非官方微信 Scheme。
_WECHAT_EXTERNAL_GATE_SCRIPT = '''<script>
(() => {
  if (document.getElementById('fin-wechat-external-gate')) return;
  const style = document.createElement('style');
  style.textContent = `
    html.fin-wechat-external-active, body.fin-wechat-external-active { overflow:hidden!important; }
    #fin-wechat-external-gate {
      position:fixed;left:0;right:0;bottom:0;height:20vh;z-index:100000;
      display:flex;align-items:center;justify-content:center;box-sizing:border-box;overflow:visible;
      padding:10px 16px calc(10px + env(safe-area-inset-bottom));
      background:rgba(246,250,248,.5);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
      box-shadow:0 -8px 28px rgba(31,62,48,.12);color:#172b26;
      font-family:Manrope,'Microsoft YaHei',sans-serif;
    }
    #fin-wechat-external-gate::before {
      content:'';position:absolute;left:0;right:0;top:-64px;height:64px;pointer-events:none;
      background:linear-gradient(180deg,rgba(246,250,248,0) 0%,rgba(246,250,248,.5) 100%);
      backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
      mask-image:linear-gradient(180deg,transparent 0%,#000 100%);
      -webkit-mask-image:linear-gradient(180deg,transparent 0%,#000 100%);
    }
    #fin-wechat-external-gate * { box-sizing:border-box; }
    #fin-wechat-external-gate [hidden] { display:none!important; }
    #fin-wechat-external-gate .fin-external-card { position:relative;z-index:1;width:100%;max-width:420px;max-height:calc(20vh - 20px);overflow-y:auto;text-align:center; }
    #fin-wechat-external-gate .fin-external-title { margin:0;font-size:16px;line-height:22px;font-weight:700; }
    #fin-wechat-external-gate .fin-external-description { margin:2px 0 8px;font-size:11.5px;line-height:18px;color:#52615a; }
    #fin-wechat-external-gate .fin-external-actions { display:flex;align-items:center;gap:10px; }
    #fin-wechat-external-gate .fin-external-copy,
    #fin-wechat-external-gate .fin-external-share {
      display:flex;align-items:center;justify-content:center;flex:1 1 0;width:0;min-width:0;min-height:40px;
      margin:0;padding:0 10px;border:0;border-radius:11px;color:#fff;
      font-size:12.5px;font-weight:600;white-space:nowrap;cursor:pointer;
    }
    #fin-wechat-external-gate .fin-external-copy { background:#07c160; }
    #fin-wechat-external-gate .fin-external-share { background:#8A939E; }
    #fin-wechat-external-gate .fin-external-copy:active { transform:translateY(1px);background:#06ad56; }
    #fin-wechat-external-gate .fin-external-share:active { transform:translateY(1px);background:#737E8A; }
    #fin-wechat-external-gate .fin-external-status { margin:6px 0 0;font-size:11px;line-height:16px;color:#52615a; }
    #fin-wechat-external-gate .fin-external-status:empty { display:none; }
    #fin-wechat-external-toast {
      position:fixed;z-index:100001;left:50%;top:42%;max-width:calc(100vw - 48px);
      padding:11px 18px;border-radius:10px;background:rgba(20,28,40,.82);color:#fff;
      font:14px/22px Manrope,'Microsoft YaHei',sans-serif;text-align:center;white-space:nowrap;
      pointer-events:none;opacity:0;visibility:hidden;transform:translate(-50%,-8px);
      transition:opacity .18s ease,transform .18s ease,visibility .18s;
    }
    #fin-wechat-external-toast.fin-external-toast-visible { opacity:1;visibility:visible;transform:translate(-50%,0); }
  `;
  document.head.appendChild(style);
  const gate = document.createElement('div');
  gate.id = 'fin-wechat-external-gate';
  gate.setAttribute('role', 'dialog');
  gate.setAttribute('aria-modal', 'true');
  gate.setAttribute('aria-label', '请在微信中查看分享内容');
  gate.innerHTML = '<section class="fin-external-card">'
    + '<h1 class="fin-external-title">查看完整内容，请在微信打开</h1>'
    + '<p class="fin-external-description">复制链接后，在微信聊天或文件传输助手中打开</p>'
    + '<div class="fin-external-actions">'
    + '<button class="fin-external-copy" type="button">复制链接，去微信打开</button>'
    + '<button class="fin-external-share" type="button" hidden>系统分享</button></div>'
    + '<p class="fin-external-status" role="status" aria-live="polite"></p></section>';
  document.body.appendChild(gate);
  document.documentElement.classList.add('fin-wechat-external-active');
  document.body.classList.add('fin-wechat-external-active');
  const copyButton = gate.querySelector('.fin-external-copy');
  const shareButton = gate.querySelector('.fin-external-share');
  const status = gate.querySelector('.fin-external-status');
  const toast = document.createElement('div');
  toast.id = 'fin-wechat-external-toast';
  toast.setAttribute('role', 'status');
  toast.setAttribute('aria-live', 'polite');
  toast.textContent = '请在微信打开并授权后查看资讯详情';
  document.body.appendChild(toast);
  let toastTimer;
  const showArticleToast = () => {
    toast.classList.add('fin-external-toast-visible');
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove('fin-external-toast-visible'), 1800);
  };
  const blockArticleClick = event => {
    const link = event.target instanceof Element ? event.target.closest('a[href*="/article/"]') : null;
    if (!link) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    showArticleToast();
  };
  document.addEventListener('click', blockArticleClick, true);
  const copyCurrentLink = async () => {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(window.location.href);
      return;
    }
    const input = document.createElement('textarea');
    input.value = window.location.href;
    input.setAttribute('readonly', '');
    input.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
    document.body.appendChild(input);
    input.focus();
    input.select();
    input.setSelectionRange(0, input.value.length);
    const copied = document.execCommand('copy');
    input.remove();
    if (!copied) throw new Error('copy failed');
  };
  copyButton.addEventListener('click', async () => {
    try {
      await copyCurrentLink();
      copyButton.textContent = '再次复制链接';
      status.textContent = '链接已复制，请打开微信，粘贴到聊天或文件传输助手后点击访问';
    } catch (error) {
      status.textContent = '自动复制失败，请复制浏览器地址栏中的链接，再到微信打开';
    }
  });
  if (typeof navigator.share === 'function') {
    shareButton.hidden = false;
    shareButton.addEventListener('click', async () => {
      try {
        await navigator.share({title: document.title, text: '财经日报分享', url: window.location.href});
        status.textContent = '如未完成分享，也可复制链接后打开微信粘贴访问';
      } catch (error) {
        if (error.name !== 'AbortError') status.textContent = '系统分享暂不可用，请使用上方复制链接按钮';
      }
    });
  }
})();
</script>'''


# 静态脚本从地址栏读取 code/state，不把授权参数拼进 HTML 或 JavaScript。
_WECHAT_CALLBACK_SCRIPT = '''<script>
(() => {
  const params = new URLSearchParams(window.location.search);
  const notice = document.createElement('div');
  notice.style.cssText = 'position:fixed;inset:0;z-index:99999;display:flex;align-items:center;justify-content:center;padding:24px;background:rgba(255,255,255,.96);color:#243047;font:16px/1.7 sans-serif;text-align:center;';
  notice.textContent = '正在完成微信授权…';
  document.body.appendChild(notice);
  fetch('wechat/callback', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    credentials: 'same-origin',
    body: JSON.stringify({code: params.get('code') || '', state: params.get('state') || ''})
  }).then(async response => {
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.detail || '微信授权失败，请重新打开分享链接');
    if (result.data && result.data.snapshot) {
      // 快照虚拟账号不落库；展示内容和授权引导，由用户主动发起完整授权。
      window.history.replaceState(null, '', window.location.pathname);
      notice.remove();
      window.finShowWechatAuthGuide();
      return;
    }
    window.location.replace(window.location.pathname + '?authorized=1');
  }).catch(error => {
    notice.textContent = error.message || '微信授权失败，请重新打开分享链接';
  });
})();
</script>'''


_WECHAT_AUTHORIZED_SCRIPT = '''<script>window.history.replaceState(null, '', window.location.pathname);</script>'''
_WECHAT_AUTH_GUIDE_SHOW_SCRIPT = '''<script>window.finShowWechatAuthGuide();</script>'''


def _share_with_script(page: str, script: str) -> str:
    if '</body>' in page:
        return page.replace('</body>', f'{script}</body>', 1)
    return page + script


def _public_share_response(
    share_id: str, page: str, request: Request, *, owner_user_id: str = '', current_user=None,
    article_id: int | None = None, code: str = '', state: str = '', snapshot: str = '', authorized: str = '',
) -> HTMLResponse:
    """Apply public access policy; a valid project login lets the owner preview without telemetry."""
    if code or state:
        # 微信回跳当前页后先完成公开回调；成功 reload 时再记录已识别访客的点击。
        page = _share_with_script(page, _WECHAT_AUTH_GUIDE_SCRIPT + _WECHAT_CALLBACK_SCRIPT)
        return HTMLResponse(page, headers={'Cache-Control': 'no-store'})
    state_user = getattr(request.state, 'user', None)
    user = state_user if state_user is not None else current_user
    is_owner = bool(owner_user_id) and str(getattr(user, 'id', '') or '') == owner_user_id
    if is_owner:
        return HTMLResponse(page, headers={'Cache-Control': 'no-store'})
    visitor_id = wechat_share_mod.visitor_id_from_cookie(request.cookies.get('fin_share_visitor'))
    is_wechat = 'micromessenger' in request.headers.get('user-agent', '').lower()
    oauth_enabled = wechat_share_mod.oauth_enabled()
    needs_auth = visitor_id is None or (wechat_share_mod.oauth_force_popup() and authorized != '1')
    show_external_gate = oauth_enabled and not is_wechat
    show_auth_guide = oauth_enabled and is_wechat and needs_auth
    if visitor_id is not None:
        try:
            wechat_share_mod.record_click(share_id, visitor_id, article_id=article_id)
        except Exception:
            # 阅读不能被统计故障阻断；日志不记录 Cookie、code 或令牌。
            logger.exception('Failed to record share click: %s', share_id)
    if show_external_gate:
        page = _share_with_script(page, _WECHAT_EXTERNAL_GATE_SCRIPT)
    elif show_auth_guide:
        # 不自动跳转微信 OAuth，由用户点击底部按钮主动发起完整授权。
        page = _share_with_script(page, _WECHAT_AUTH_GUIDE_SCRIPT + _WECHAT_AUTH_GUIDE_SHOW_SCRIPT)
    elif snapshot == '1':
        page = _share_with_script(page, _WECHAT_AUTH_GUIDE_SCRIPT)
    if authorized == '1':
        page = _share_with_script(page, _WECHAT_AUTHORIZED_SCRIPT)
    return HTMLResponse(page, headers={'Cache-Control': 'no-store'})


@app.get("/share/{share_id}/article/{article_id}", include_in_schema=False)
def share_article_page(
    share_id: str, article_id: int, request: Request, code: str = '', state: str = '', snapshot: str = '', authorized: str = '',
    current_user=Depends(get_optional_user_from_request),
):
    page = share_mod.render_share_article(share_id, article_id)
    if page is None:
        raise HTTPException(status_code=404, detail='资讯不存在或不属于该分享')
    stored = share_mod.load_share_report(share_id)
    return _public_share_response(
        share_id, page, request, owner_user_id=str((stored or {}).get('share', {}).get('owner_user_id') or ''),
        current_user=current_user, article_id=article_id, code=code, state=state, snapshot=snapshot, authorized=authorized,
    )


@app.get("/share/{share_id}", include_in_schema=False)
def share_page(
    share_id: str, request: Request, code: str = '', state: str = '', snapshot: str = '', authorized: str = '',
    current_user=Depends(get_optional_user_from_request),
):
    stored = share_mod.load_share_report(share_id)
    if stored is None:
        page = share_mod.render_file_share(share_id)
        if page is not None:
            return _public_share_response(share_id, page, request, owner_user_id='', current_user=current_user, code=code, state=state, snapshot=snapshot, authorized=authorized)
        # Very old file-only shares without a JSON manifest remain compatible.
        return FileResponse(_share_path(share_id, ".html"), media_type="text/html")
    page = share_mod.render_stored_share(share_id)
    if page is None:
        raise HTTPException(status_code=404, detail='分享不存在')
    return _public_share_response(
        share_id, page, request, owner_user_id=str(stored['share'].get('owner_user_id') or ''),
        current_user=current_user, code=code, state=state, snapshot=snapshot, authorized=authorized,
    )


_PUSH_CODE = __import__("re").compile(r"^[A-Za-z0-9]{8,32}$")


@app.get("/pushadd/{code}", include_in_schema=False)
def push_add(code: str) -> RedirectResponse:
    """App 推送短链：只负责跳转到 H5，不返回日报正文。"""
    if not _PUSH_CODE.match(code):
        raise HTTPException(status_code=404, detail="推送链接不存在")
    with ingest_mod._get_session() as db:
        task = subscription_mod.get_task_by_code(db, code)
        if task is None or not task.url:
            raise HTTPException(status_code=404, detail="推送链接不存在")
        return RedirectResponse(task.url, status_code=302)


@app.post("/api/share/generate")
def share_generate(req: ShareReportRequest, request: Request) -> dict:
    """登录用户生成数据库分享；文章内容仅按关联文章 ID 从业务库读取。"""
    owner_user_id = _request_owner(request)
    try:
        result = share_mod.build_share(
            req.model_dump(exclude_none=True), screenshot=True, bill_template=True,
            owner_user_id=owner_user_id,
        )
    except credits_mod.TemplatePaymentError as exc:
        raise HTTPException(status_code=exc.status, detail={'message': str(exc), 'balance': exc.balance}) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return {"code": 0, "data": result}


@app.get("/api/share/list")
def share_list(request: Request, limit: int = Query(20, ge=1, le=100)) -> dict:
    """当前登录用户最近生成的数据库分享及真实点击统计。"""
    owner_user_id = _request_owner(request)
    return {"code": 0, "data": wechat_share_mod.list_shares(owner_user_id, limit)}


@app.post('/api/share/{share_id}/unlock')
def share_unlock(share_id: str, req: ShareUnlockRequest, request: Request) -> dict:
    """Persist a single-share permanent entitlement or a current-day pass after payment."""
    owner_user_id = _request_owner(request)
    try:
        result = wechat_share_mod.unlock_share(owner_user_id, share_id, req.mode)
    except LookupError:
        raise HTTPException(status_code=404, detail='分享不存在') from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if not result.get('ok'):
        status = result.get('status') or (402 if result.get('error') == 'insufficient' else 400)
        raise HTTPException(status_code=status, detail=result)
    return {'code': 0, 'data': result}


@app.get('/api/share/{share_id}/stats')
def share_detail_stats(share_id: str, request: Request) -> dict:
    """仅分享所有者可查看微信访客头像、昵称及逐人点击次数。"""
    owner_user_id = _request_owner(request)
    try:
        return {'code': 0, 'data': wechat_share_mod.share_stats(share_id, owner_user_id)}
    except LookupError:
        raise HTTPException(status_code=404, detail='分享不存在') from None


@app.get('/api/share/{share_id}/stats/visitors/{visitor_id}')
def share_visitor_article_stats(share_id: str, visitor_id: int, request: Request) -> dict:
    """仅分享所有者可查看指定访客阅读过的文章及逐篇打开次数。"""
    owner_user_id = _request_owner(request)
    try:
        return {'code': 0, 'data': wechat_share_mod.visitor_article_stats(share_id, owner_user_id, visitor_id)}
    except LookupError:
        raise HTTPException(status_code=404, detail='分享或访客不存在') from None


class ConversationSaveRequest(BaseModel):
    thread_id: str = ''
    turn: dict


@app.get('/api/conversations')
def conversation_list() -> dict:
    return {'data': conversations.list_conversations()}


@app.put('/api/conversations/{session_id}')
def conversation_save(session_id: str, req: ConversationSaveRequest) -> dict:
    if not __import__('re').fullmatch(r'[a-zA-Z0-9-]{1,64}', session_id):
        raise HTTPException(422, 'Invalid conversation id')
    try:
        conversations.save_turn(session_id, req.thread_id, req.turn)
    except LookupError:
        raise HTTPException(404, 'Conversation not found') from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {'data': {'ok': True}}


@app.get('/api/conversations/{session_id}/turns')
def conversation_turns(session_id: str, before: int | None = None, limit: int = Query(10, ge=1, le=30)) -> dict:
    try:
        return {'data': conversations.get_turns(session_id, before, limit)}
    except LookupError:
        raise HTTPException(404, 'Conversation not found') from None


@app.get('/api/reports/{kind}/content')
def report_content(kind: str) -> dict:
    from datetime import date
    try:
        user_id, external_user_id, gateway_user_id = subscription_mod.current_user()
        with ingest_mod._get_session() as db:
            return {'data': subscription_mod.report_content(db, user_id, kind, date.today(), external_user_id=external_user_id, gateway_user_id=gateway_user_id)}
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except LookupError as exc:
        raise HTTPException(409, str(exc)) from None


# ---------------------------------------------------------------------------
# 洗稿入库文章库 REST API
# ---------------------------------------------------------------------------


class IngestRequest(BaseModel):
    keywords: list[str]
    max_results_per_keyword: int = 10


@app.post("/api/articles/ingest")
def articles_ingest(req: IngestRequest) -> dict:
    """REST 方式触发 搜索->洗稿->入库 流水线（与对话工具同一条链路）。"""
    if not req.keywords:
        raise HTTPException(status_code=400, detail="keywords 不能为空")
    batch_no = datetime.now().strftime("%Y%m%d%H%M%S")
    total = {"batch_no": batch_no, "result": 0, "new": 0, "dup": 0, "fail": 0, "details": []}
    for kw in req.keywords[:5]:
        stats = ingest_mod.ingest_keyword(kw, count=req.max_results_per_keyword, batch_no=batch_no)
        for k in ("result", "new", "dup", "fail"):
            total[k] += stats[k]
        total["details"].append(stats)
    return {"code": 0, "data": total}


@app.get("/api/articles")
def articles_list(
    fetch_date: str | None = None,
    keyword: str | None = None,
    category: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    """分页查询已入库文章（不含正文，发布时间倒序）。category: macro/bank/ins/sec。"""
    return {"code": 0, "data": ingest_mod.list_articles(fetch_date, keyword, category, page, page_size)}


@app.get("/api/articles/category_summary")
def articles_category_summary(latest: int = 3) -> dict:
    """四大栏目总量与最新 N 篇（主页分类卡片数据源）。"""
    return {"code": 0, "data": ingest_mod.category_summary(latest)}


@app.get("/api/articles/{article_id}")
def articles_detail(article_id: int) -> dict:
    """查询单篇入库文章详情（含洗稿后的 Markdown 正文）。"""
    item = ingest_mod.get_article(article_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Article not found")
    return {"code": 0, "data": item}


# ---------------------------------------------------------------------------
# 早/午/晚报定时生成与推送
# ---------------------------------------------------------------------------

_gateway_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _business_lifespan(application):
    # Missing/broken MySQL must fail startup, never silently create a local DB.
    def validate_database():
        from app.gateway.auth.repositories.factory import create_user_repository
        from deerflow.config import get_app_config
        from deerflow.extensions.host_access import bind_host_access
        from prism_ext.user_repository import MySQLUserRepository
        MySQLUserRepository()  # Reject the old DB before schema initialization.
        if getattr(create_user_repository(None), "email_free", False) is not True:
            raise RuntimeError("产品登录必须使用无邮箱用户仓储")
        bindings = bind_host_access(getattr(get_app_config(), "plugins", ()))
        if any(binding.access.skill_mutations.owners for binding in bindings.values()):
            raise RuntimeError("MySQL 产品账户尚不支持框架 skill mutations；请保持该可选能力关闭")
        with ingest_mod._get_session():
            pass
    await asyncio.to_thread(validate_database)
    async with _gateway_lifespan(application):
        daily_report_mod.start_scheduler()
        yield


app.router.lifespan_context = _business_lifespan


class ReportGenerateRequest(BaseModel):
    kind: str  # morning / noon / evening
    publish_now: bool = True  # 手动触发时立即推送（不等推送时间）
    force: bool = False  # 运维调试用：跳过获取时间闸门


@app.get("/api/reports/today")
def reports_today() -> dict:
    """今日日报卡片；已订阅返回个人场次，未订阅返回三场公共日报。"""
    try:
        user_id, external_user_id, gateway_user_id = subscription_mod.current_user()
        with ingest_mod._get_session() as db:
            return {"code": 0, "data": subscription_mod.today_reports(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)}
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from None


@app.post("/api/reports/generate")
def reports_generate(req: ReportGenerateRequest) -> dict:
    """手动触发某期日报生成；未到该场次获取时间时拒绝（除非 force）。"""
    if req.kind not in daily_report_mod.REPORT_KINDS:
        raise HTTPException(status_code=400, detail="kind 必须是 morning/noon/evening")
    if not req.force and not daily_report_mod.available_now(req.kind):
        cfg = daily_report_mod.REPORT_KINDS[req.kind]
        avail = "、".join(daily_report_mod.REPORT_KINDS[k]["name"] for k in daily_report_mod.available_kinds()) or "暂无"
        raise HTTPException(
            status_code=400,
            detail=f"{cfg['name']}要到 {cfg['fetch_time']} 才获取内容，现在生成没有内容。当前可生成：{avail}",
        )
    result = daily_report_mod.collect_and_classify(req.kind)
    if result.get("ok") and req.publish_now:
        # 新流水线生成后即为 classified，推送由订阅调度依据分类日报数据完成
        result["status"] = "classified"
    return {"code": 0, "data": result}


class ReportConfigSetRequest(BaseModel):
    key: str
    value: str


@app.get("/api/reports/config")
def reports_config() -> dict:
    """返回 fin_report_config 表内实际配置。"""
    try:
        subscription_mod.current_user()
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from None
    with ingest_mod._get_session() as db:
        return {"code": 0, "data": report_config_mod.all_config(db)}


@app.put("/api/reports/config")
def reports_config_set(req: ReportConfigSetRequest) -> dict:
    """更新日报抓取配置项；key 限定已知配置，value 按 key 语义校验并归一化。"""
    try:
        subscription_mod.current_user()
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from None
    key = (req.key or "").strip()
    if key not in report_config_mod.DEFAULTS:
        raise HTTPException(400, f"未知配置项：{key}；可选：{'、'.join(report_config_mod.DEFAULTS)}")
    try:
        value = report_config_mod.normalize_value(key, req.value or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    with ingest_mod._get_session() as db:
        report_config_mod.set_value(db, key, value)
        return {"code": 0, "data": report_config_mod.all_config(db)}


class SubscriptionSaveRequest(BaseModel):
    categories: list[str]
    kinds: list[str]


class SubscriptionPushRequest(BaseModel):
    kind: str
    day: str | None = None


def _subscription_user() -> tuple[str, str, str]:
    try:
        return subscription_mod.current_user()
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from None


def _parse_report_ids(raw: str) -> list[int]:
    try:
        ids = list(dict.fromkeys(int(value) for value in raw.split(",") if value.strip()))
    except ValueError:
        raise HTTPException(422, "ids 必须是逗号分隔的整数") from None
    if not ids or len(ids) > 20:
        raise HTTPException(422, "ids 数量必须在 1 到 20 之间")
    return ids


@app.get("/api/reports/category-articles")
def report_category_articles(ids: str = Query(..., min_length=1, max_length=200)) -> dict:
    """按分类日报 IDs 组装日报咨询列表；仅供登录后的首页/订阅记录内部调用。"""
    _subscription_user()
    report_ids = _parse_report_ids(ids)
    with ingest_mod._get_session() as db:
        try:
            return {"code": 0, "data": category_mod.articles_response(db, report_ids)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None


@app.get("/api/reports/push-view/{code}")
def report_push_view(code: str) -> dict:
    """App 推送落地页内容：通过短码解析分类日报，不返回内部 IDs。"""
    user_id, _, _ = _subscription_user()
    if not _PUSH_CODE.match(code):
        raise HTTPException(404, "推送记录不存在")
    with ingest_mod._get_session() as db:
        task = subscription_mod.get_task_by_code(db, code)
        if task is None or task.user_id != user_id:
            raise HTTPException(404, "推送记录不存在")
        report_ids = _parse_report_ids(task.category_report_ids)
        try:
            return {"code": 0, "data": category_mod.articles_response(db, report_ids)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None


@app.get("/api/reports/subscriptions/options")
def report_subscription_options() -> dict:
    """订阅类别与场次选项（订阅弹层数据源）。"""
    return {"code": 0, "data": subscription_mod.options()}


@app.get("/api/reports/subscriptions")
def report_subscriptions_get() -> dict:
    """我的订阅；从未订阅返回 null。"""
    user_id, external_user_id, gateway_user_id = _subscription_user()
    with ingest_mod._get_session() as db:
        row = subscription_mod.get_subscription(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)
        return {"code": 0, "data": subscription_mod._data(row)}


@app.put("/api/reports/subscriptions")
def report_subscriptions_put(req: SubscriptionSaveRequest) -> dict:
    """保存我的订阅（原子更新栏目与场次）。"""
    user_id, external_user_id, gateway_user_id = _subscription_user()
    with ingest_mod._get_session() as db:
        try:
            return {"code": 0, "data": subscription_mod.save_subscription(db, user_id, external_user_id, gateway_user_id, req.categories, req.kinds)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None


@app.delete("/api/reports/subscriptions")
def report_subscriptions_delete() -> dict:
    """取消我的订阅，并取消本人未发送任务。"""
    user_id, external_user_id, gateway_user_id = _subscription_user()
    with ingest_mod._get_session() as db:
        data = subscription_mod.cancel_subscription(db, user_id, external_user_id=external_user_id, gateway_user_id=gateway_user_id)
        if data is None:
            raise HTTPException(400, "当前没有订阅")
        return {"code": 0, "data": data}


@app.get("/api/reports/push-tasks")
def report_push_tasks(range: str = Query("all", pattern="^(all|today|yesterday|earlier)$"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)) -> dict:
    """我的订阅推送记录。"""
    user_id, _, _ = _subscription_user()
    with ingest_mod._get_session() as db:
        return {"code": 0, "data": subscription_mod.list_tasks(db, user_id, range, page, page_size)}


@app.get("/api/reports/push-tasks/{task_id}")
def report_push_task(task_id: int) -> dict:
    """推送任务详情；只能读取本人任务。"""
    user_id, _, _ = _subscription_user()
    with ingest_mod._get_session() as db:
        data = subscription_mod.get_task(db, task_id, user_id)
        if data is None:
            raise HTTPException(404, "推送记录不存在")
        return {"code": 0, "data": data}


@app.post("/api/reports/category/generate")
def report_category_generate(req: SubscriptionPushRequest) -> dict:
    """调试：按场次窗口从文章库生成分类日报，不发送推送。"""
    from datetime import date
    with ingest_mod._get_session() as db:
        try:
            day = date.fromisoformat(req.day) if req.day else date.today()
            return {"code": 0, "data": category_mod.generate_category_reports(db, req.kind, day)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None


@app.post("/api/reports/push/prepare")
def report_push_prepare(req: SubscriptionPushRequest) -> dict:
    """调试：组装订阅用户的推送任务，不发送。"""
    from datetime import date
    with ingest_mod._get_session() as db:
        try:
            day = date.fromisoformat(req.day) if req.day else date.today()
            return {"code": 0, "data": subscription_mod.prepare_slot_tasks(db, req.kind, day)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None


@app.post("/api/reports/push/dispatch")
def report_push_dispatch(req: SubscriptionPushRequest) -> dict:
    """调试：发送已组装的 pending 推送任务。"""
    from datetime import date
    with ingest_mod._get_session() as db:
        try:
            day = date.fromisoformat(req.day) if req.day else date.today()
            return {"code": 0, "data": subscription_mod.dispatch_slot_push(db, req.kind, day)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None


# ---------------------------------------------------------------------------
# 积分账本（余额唯一来源：hc；本地保留模板订单、扣减流水与分享解锁权益）
# ---------------------------------------------------------------------------


class CreditDeductRequest(BaseModel):
    scene: str  # share_single / share_day / chat_turn / report_generate
    ref_id: str = ""
    remark: str = ""


@app.get("/api/credits/balance")
def credits_balance() -> dict:
    return {"code": 0, "data": credits_mod.get_balance()}


@app.post("/api/credits/deduct")
def credits_deduct(req: CreditDeductRequest) -> dict:
    result = credits_mod.deduct(req.scene, req.ref_id, req.remark)
    if not result.get("ok"):
        # 优先用 hc 返回的建议状态码（如余额不足 402 / 服务未启用 503 / 无 token 401 / 接口异常 502）
        status = result.get("status") or (402 if result.get("error") == "insufficient" else 400)
        raise HTTPException(status_code=status, detail=result)
    return {"code": 0, "data": result}


@app.get("/api/credits/check")
def credits_check(scene: str, ref_id: str = "") -> dict:
    """操作前校验余额是否够扣（不扣分）。余额不足返回 402。"""
    result = credits_mod.check_balance(scene, ref_id)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result)
    if not result.get("enough"):
        raise HTTPException(
            status_code=402,
            detail={"error": "insufficient", "balance": result.get("balance", 0), "cost": result.get("cost", 0)},
        )
    return {"code": 0, "data": result}


@app.get("/api/credits/records")
def credits_records(page: int = 1, page_size: int = 20) -> dict:
    return {"code": 0, "data": credits_mod.list_records(page, page_size)}
