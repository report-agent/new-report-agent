"""内部平台（hc-agent-manager）用户体系对接——登录与身份（积分扣减见 hc_agent_client.py）。

分层（与 app/gateway/hc_agent_client.py 分工）：
    底层签名客户端 = hc_agent_client.call_open_api（同事维护，三个接口通用）
    本模块 = 用户体系业务层：
      POST /api/v1/auth/hzy/exchange  授权码 → 令牌 → 用户信息 → 本地开户 → 本站会话 Cookie
      GET  /api/v1/auth/hzy/profile   当前登录用户的内部平台档案（实时拉取，失败回退缓存）
      GET  /api/v1/auth/hzy/config    前端登录模式探测
      （令牌加密托管 + 过期自动刷新；本地积分账本按登录用户隔离）

链路（对接文档 v1.0，签名与连通已实测验证）：
    平台用户登录态 GET /api/oauth2/getAuthorizeCode?clientId=32&redirectUri=回调&type=1
      → 90 秒一次性授权码 → exchange → accessToken(14d)/refreshToken(30d) → userinfo

配置（环境变量，与 hc_agent_client 共用 HC_AGENT_*；可在 backend/.env 覆盖）：
- ``HC_AGENT_BASE_URL``         —— 与扣减共用；本地未配 hosts 时可填 IP（如 http://<hc-agent-host>）
- ``HC_AGENT_HOST_HEADER``      —— 本地 IP 直连时附带 Host 头（如 hc-agent.internal.example.com），域名直连则留空
- ``HC_AGENT_CLIENT_ID/SECRET`` —— 与扣减共用（实测 32|123456，x-client-id 头同值）
- ``HC_AGENT_LOGIN_ENABLED``    —— 登录路由总开关（默认 false=行为与未对接完全一致；
                                    独立于扣减开关 HC_AGENT_ENABLED，互不影响）
- ``HCZY_MOCK``                 —— 本地自测模拟登录（默认 false；开启后 exchange 不调平台，
                                    授权码 mock:昵称:手机号 或任意值即换 mock 会话。
                                    仅限本机自测，测试服/真实联调必须保持 false）

红线（对接文档 §7）：令牌 Fernet 加密存 fin_hzy_token，严禁下发前端或写日志；
错误处理按平台 msg 分支，不能只看 code（502/505/500 在不同接口含义不同）；
平台身份绑定 fin_user(platform, external_user_id)，所有本站关联统一使用用户 UUID。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import time
from datetime import datetime, timedelta

from cryptography.fernet import Fernet
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

import app.gateway.auth_middleware as _auth_mw
import app.gateway.csrf_middleware as _csrf_mw
from app.gateway.app import app  # deer-flow Gateway 应用（与 prism_ext.server 同一个单例）
from app.gateway.auth.config import get_auth_config
from app.gateway.auth.jwt import create_access_token
from app.gateway.auth.session_cookie import set_session_cookie
from app.gateway.deps import get_local_provider
from app.gateway.hc_agent_client import HCAgentAPIError, HCAgentConfig, call_open_api, get_hc_config
from deerflow.utils.file_io import await_drained
from prism_ext.business_db import get_session as _get_session
from prism_ext.identity import FinUser, HzyToken, platform_identity

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 配置（与 hc_agent_client 共用 HC_AGENT_*，另加登录专属开关/Host 头）
# ---------------------------------------------------------------------------

LOGIN_ENABLED = os.getenv("HC_AGENT_LOGIN_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
HOST_HEADER = os.getenv("HC_AGENT_HOST_HEADER", "").strip()  # 本地 IP 直连时的 Host 头；域名直连留空
MOCK = os.getenv("HCZY_MOCK", "false").strip().lower() in {"1", "true", "yes", "on"}  # 本地自测模拟登录


def _login_config() -> HCAgentConfig:
    """登录用配置：复用全局 HC_AGENT_*，但启用判定只看 LOGIN_ENABLED（与扣减开关解耦）。"""
    cfg = get_hc_config()
    if not cfg.base_url:
        raise HTTPException(status_code=503, detail="内部平台未配置（HC_AGENT_BASE_URL 为空）")
    return cfg


def _hc_call(cfg: HCAgentConfig, path: str, body: dict) -> dict:
    """带 Host 头（本地 IP 直连场景）的签名调用；平台错误统一转 HTTPException 并透传 msg。"""
    extra = {"Host": HOST_HEADER} if HOST_HEADER else None
    try:
        return call_open_api(path, body, config=cfg, extra_headers=extra)
    except HCAgentAPIError as exc:
        raise HTTPException(status_code=502, detail=f"内部平台接口错误 [{exc.code}] {exc.msg}") from None


# ---------------------------------------------------------------------------
# 存储（随 _Base.metadata.create_all 自动建表）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 令牌加解密（Fernet，密钥由本站 JWT 密钥派生，无需额外管理密钥文件）
# ---------------------------------------------------------------------------

_FERNET_CACHE: tuple | None = None


def _fernet():
    global _FERNET_CACHE
    if _FERNET_CACHE is None:
        key = base64.urlsafe_b64encode(hashlib.sha256(b"hzy-token-v1|" + get_auth_config().jwt_secret.encode()).digest())
        _FERNET_CACHE = (Fernet(key),)
    return _FERNET_CACHE[0]


def _enc(text: str) -> str:
    return _fernet().encrypt(text.encode("utf-8")).decode("ascii")


def _dec(text: str) -> str:
    return _fernet().decrypt(text.encode("ascii")).decode("utf-8")


# ---------------------------------------------------------------------------
# 平台接口封装（全部走 call_open_api）
# ---------------------------------------------------------------------------


def hzy_authorize_by_code(cfg: HCAgentConfig, code: str) -> dict:
    """授权码换令牌对。失败（无效/过期/已用）抛 401，msg 透传平台原文。"""
    try:
        return call_open_api("/api/oauth2/authorize", {"grantType": "AUTHORIZATION_CODE", "code": code},
                             config=cfg, extra_headers={"Host": HOST_HEADER} if HOST_HEADER else None)
    except HCAgentAPIError as exc:
        raise HTTPException(status_code=401, detail=f"授权码换取令牌失败: {exc.msg}") from None


def hzy_refresh(cfg: HCAgentConfig, refresh_token: str) -> dict:
    """刷新令牌（成功后 refreshToken 沿用旧值）。"""
    try:
        return call_open_api("/api/oauth2/authorize", {"grantType": "REFRESH_TOKEN", "refreshToken": refresh_token},
                             config=cfg, extra_headers={"Host": HOST_HEADER} if HOST_HEADER else None)
    except HCAgentAPIError as exc:
        raise HTTPException(status_code=401, detail=f"刷新令牌失败: {exc.msg}") from None


def hzy_userinfo(cfg: HCAgentConfig, access_token: str) -> dict:
    """按 accessToken 拉用户信息（返回业务 data；505 用户失效等由调用方按 msg 处理）。"""
    return _hc_call(cfg, "/api/oauth2/userinfo/by-token", {"accessToken": access_token})


# ---------------------------------------------------------------------------
# 本地自测模拟登录（HCZY_MOCK=true）：不调平台，按授权码本地造会话。
# 授权码 mock:昵称:手机号 → 档案即用该昵称/手机号；其他任意码 → 默认昵称。
# id 由码派生（md5 前 10 位）：同码=同用户（幂等，可重复登录），不同码=不同用户（可测多用户）。
# ---------------------------------------------------------------------------


def _mock_exchange_payload(code: str) -> tuple[dict, dict]:
    """构造 (token, userinfo)，形态与平台真实返回一致，后续流程（开户/落库/签会话）完全共用。"""
    digest = hashlib.md5(code.encode("utf-8")).hexdigest()
    parts = code.split(":")
    nickname = parts[1].strip() if len(parts) >= 2 and parts[1].strip() else f"测试用户{digest[:4]}"
    phone = parts[2].strip() if len(parts) >= 3 and parts[2].strip() else ""
    userinfo = {
        "id": digest[:10],
        "nickname": nickname,
        "avatar": "",
        "phone": phone,
        "remainingPoints": "0",
    }
    token = {
        "accessToken": f"mock_at_{digest}",
        "refreshToken": f"mock_rt_{digest}",
        "expiresIn": 30 * 24 * 3600,  # 与 refreshToken 同寿命，本地自测不触发自动刷新
    }
    return token, userinfo


# ---------------------------------------------------------------------------
# 令牌托管：读取/刷新（过期自动刷新一次；refresh 也失效则需重新授权）
# ---------------------------------------------------------------------------

_REFRESH_MARGIN_SECONDS = 60


def _parse_hzy_expires(token: dict) -> tuple[datetime, datetime]:
    now = datetime.now()
    return (
        now.replace(microsecond=0) + timedelta(seconds=int(token.get("expiresIn") or 1209600)),
        now.replace(microsecond=0) + timedelta(seconds=30 * 24 * 3600),
    )


def save_tokens(user_id: str, token: dict) -> None:
    access_exp, refresh_exp = _parse_hzy_expires(token)
    with _get_session() as db:
        row = db.get(HzyToken, user_id)
        if row is None:
            db.add(HzyToken(
                user_id=user_id,
                access_enc=_enc(token["accessToken"]),
                refresh_enc=_enc(token.get("refreshToken") or ""),
                access_exp=access_exp,
                refresh_exp=refresh_exp,
            ))
        else:
            row.access_enc = _enc(token["accessToken"])
            if token.get("refreshToken"):
                row.refresh_enc = _enc(token["refreshToken"])
            row.access_exp = access_exp
            row.refresh_exp = refresh_exp
        db.commit()


def get_valid_access_token(user_id: str, *, auto_refresh: bool = True) -> str | None:
    """取有效 accessToken；过期自动刷新；刷新也失效返回 None（需重新授权）。"""
    with _get_session() as db:
        row = db.get(HzyToken, user_id)
        if row is None:
            return None
        access, refresh = _dec(row.access_enc), _dec(row.refresh_enc)
        access_exp, refresh_exp = row.access_exp, row.refresh_exp
    if access_exp.timestamp() - time.time() > _REFRESH_MARGIN_SECONDS:
        return access
    if not auto_refresh or not refresh or refresh_exp.timestamp() - time.time() <= 0:
        return None
    try:
        token = hzy_refresh(_login_config(), refresh)
    except HTTPException:
        logger.warning("内部平台 refreshToken 已失效，用户 %s 需重新授权", user_id)
        return None
    save_tokens(user_id, token)
    return token["accessToken"]


# ---------------------------------------------------------------------------
# 本地开户 / 身份绑定
# ---------------------------------------------------------------------------


async def _provision_hzy_user(provider, userinfo: dict):
    """按 (provider='hzy', oauth_id=内部平台id) 查找/开户本地用户。"""
    hzy_id = str(userinfo.get("id") or "").strip()
    if not hzy_id:
        raise HTTPException(status_code=502, detail="内部平台用户信息缺少 id")
    user = await provider.get_user_by_oauth("hzy", hzy_id)
    if user is not None:
        if getattr(user, "disabled", False):
            raise HTTPException(status_code=403, detail="该账号已被禁用，请联系管理员")
        return user
    try:
        return await provider.create_oauth_user(
            email=None,
            oauth_provider="hzy",
            oauth_id=hzy_id,
        )
    except (IntegrityError, ValueError):
        # Concurrent first sign-in resolves the unique platform subject again.
        user = await provider.get_user_by_oauth("hzy", hzy_id)
        if user is not None and not user.disabled:
            return user
        raise HTTPException(status_code=409, detail="该内部平台账号状态已变化，请重新进入") from None


def upsert_identity(user_id: str, userinfo: dict) -> None:
    with _get_session() as db:
        row = db.get(FinUser, user_id)
        if row is None or row.status != "active" or row.platform != "hzy" or row.external_user_id != str(userinfo.get("id") or ""):
            raise HTTPException(status_code=403, detail="平台身份不匹配或账户已禁用")
        for key in ("nickname", "avatar", "phone"):
            setattr(row, key, str(userinfo.get(key) or ""))
        row.last_login_at = datetime.now()
        db.commit()


def get_identity(user_id: str) -> dict | None:
    return platform_identity(user_id)


# ---------------------------------------------------------------------------
# 公开路径 / CSRF 豁免（沿用 server.py 对网关白名单打补丁的既有做法）
# ---------------------------------------------------------------------------

_HZY_PUBLIC_PATHS = frozenset({
    "/api/v1/auth/hzy/config",    # 前端判断登录模式（公开，无敏感信息）
    "/api/v1/auth/hzy/exchange",  # 授权码换会话：回调页无既有会话，必须公开
})
_auth_mw._PUBLIC_EXACT_PATHS = frozenset(set(_auth_mw._PUBLIC_EXACT_PATHS) | _HZY_PUBLIC_PATHS)
# exchange 视为 auth 端点：免 CSRF（首访无令牌）且成功后由 CSRF 中间件下发 csrf_token cookie
_csrf_mw._CSRF_EXEMPT_EXACT_PATHS = frozenset(set(_csrf_mw._CSRF_EXEMPT_EXACT_PATHS) | {"/api/v1/auth/hzy/exchange"})
_csrf_mw._AUTH_EXEMPT_PATHS = frozenset(set(_csrf_mw._AUTH_EXEMPT_PATHS) | {"/api/v1/auth/hzy/exchange"})


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


class HzyExchangeRequest(BaseModel):
    code: str


@app.get("/api/v1/auth/hzy/config")
def hzy_config() -> dict:
    """前端登录模式开关：enabled=true 时走内部平台授权登录，false 维持本地管理员模式。"""
    return {"code": 0, "data": {"enabled": LOGIN_ENABLED, "mock": MOCK}}


@app.post("/api/v1/auth/hzy/exchange")
async def hzy_exchange(req: HzyExchangeRequest, request: Request, response: Response) -> dict:
    """授权码 → 内部平台令牌 → 用户信息 → 本地开户 → 签发本站会话 Cookie。"""
    if not LOGIN_ENABLED:
        raise HTTPException(status_code=403, detail="内部平台登录未启用")
    code = (req.code or "").strip()
    if not code or len(code) > 512:
        raise HTTPException(status_code=422, detail="缺少有效授权码")

    if MOCK:  # 本地自测：不调平台，本地造会话（后续开户/落库/签 Cookie 与真实链路共用）
        token, userinfo = _mock_exchange_payload(code)
    else:
        cfg = _login_config()
        token = await asyncio.to_thread(hzy_authorize_by_code, cfg, code)
        if not token.get("accessToken"):
            raise HTTPException(status_code=502, detail="内部平台响应缺少 accessToken")
        userinfo = await asyncio.to_thread(hzy_userinfo, cfg, token["accessToken"])

    user = await _provision_hzy_user(get_local_provider(), userinfo)
    user_id = str(user.id)
    await await_drained(asyncio.to_thread(upsert_identity, user_id, userinfo))
    await await_drained(asyncio.to_thread(save_tokens, user_id, token))

    jwt_token = create_access_token(str(user.id), token_version=user.token_version)
    set_session_cookie(response, request, jwt_token, default_remember_me=True)
    logger.info("内部平台登录成功: hzy_id=%s -> %s", userinfo.get("id"), user_id)
    profile = {k: userinfo.get(k) for k in ("id", "nickname", "avatar", "phone", "remainingPoints")}
    # 内部平台门户以跨站 iframe 嵌入本站，浏览器第三方 Cookie 策略会拦掉 Set-Cookie：
    # 响应体同步下发本站会话 JWT，前端改用 Authorization: Bearer 携带（CSRF 中间件
    # 对带 Authorization 的请求已豁免）。Set-Cookie 保留，本地直开/非 iframe 场景
    # 仍走 Cookie 会话——双模式兼容，互不影响。
    return {"code": 0, "data": {"user": {"id": user_id, "username": user.username, "nickname": userinfo.get("nickname", ""), "external_user_id": str(userinfo["id"])}, "profile": profile, "token": jwt_token, "tokenType": "bearer"}}


@app.get("/api/v1/auth/hzy/profile")
def hzy_profile() -> dict:
    """当前登录用户的内部平台档案（优先实时拉取，失败回退缓存快照）。"""
    from deerflow.runtime.user_context import get_current_user

    user = get_current_user()
    if user is None or not getattr(user, "id", None):
        raise HTTPException(status_code=401, detail="未登录")
    user_id = str(user.id)

    cached = get_identity(user_id) or {}
    if MOCK:  # 本地自测：直接回缓存快照，不调平台
        if cached:
            return {"code": 0, "data": {"profile": cached, "stale": False, "mock": True}}
        raise HTTPException(status_code=404, detail="当前用户未绑定内部平台身份")
    token = get_valid_access_token(user_id)
    if token:
        try:
            userinfo = hzy_userinfo(_login_config(), token)
            upsert_identity(user_id, userinfo)
            return {"code": 0, "data": {"profile": userinfo, "stale": False}}
        except HTTPException as exc:
            logger.warning("内部平台实时档案拉取失败(%s)，回退缓存", exc.detail)
    if cached:
        return {"code": 0, "data": {"profile": cached, "stale": True}}
    raise HTTPException(status_code=404, detail="当前用户未绑定内部平台身份")
