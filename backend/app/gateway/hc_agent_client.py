"""hc-agent-manager 用户 / 积分对接客户端（第三方智能体接入方）。

分层设计（按对接文档 v1.0）：

- **通用底层** ``call_open_api(path, body, *, config=None)`` —— 入参只需接口 path，完整 URL 由方法内部用 ``base_url`` 拼接
  严格复刻文档 §2.3 的 ``call_open_api``：整理 body → 字典序拼接 → 拼接签名原文
  ``{client_id}|{secret}|{timestamp}|{nonce}|{bodySorted}`` → MD5 → 带签名头 POST，
  返回业务 ``data``（非 200 抛 ``HCAgentAPIError``）。任何上层接口都复用它。

- **具体接口**（均调用 ``call_open_api``，仅负责拼装自身 body / 解析返回）：
  - ``HCAgentClient.authorize``        → ``POST /api/oauth2/authorize``
  - ``HCAgentClient.get_userinfo``     → ``POST /api/oauth2/userinfo/by-token``
  - ``HCAgentClient.deduct_points``    → ``POST /api/points/deduct``

- **业务便捷函数**（供本项目积分账本调用）：
  ``deduct_via_hc(...)`` / ``HCAgentDeductError`` —— 同步调用 hc 扣减，**未启用 / 无 token /
  网络异常 / 业务 ``code != 200`` 一律抛 ``HCAgentDeductError``**（满足「接口异常或错误码必须
  提示错误」的要求）；``get_remaining_points(...)`` 用于回填本地操作记录的剩余余额。
  ``report_deduction`` / ``schedule_deduction`` 为旧版「静默上报」便捷函数，已不再作为主路径。
  所有扣减点沿用项目已定义的 ``SCENE_COST``，绝不自创扣减场景或金额。

配置（环境变量，均带默认值，可在 backend/.env 覆盖）：

- ``HC_AGENT_BASE_URL``        —— hc 服务 Base URL（测试 / 生产），**为空则不启用扣减**
- ``HC_AGENT_CLIENT_ID``       —— 签名用的 client_id 字符串（文档中的 client_id），默认 ``"32"``；
                                  同时直接作为请求头 ``x-client-id`` 的值（两者统一，不再单独配置主键 ID）
- ``HC_AGENT_CLIENT_SECRET``   —— 签名用的 secret，默认 ``"123456"``
- ``HC_AGENT_ACCESS_TOKEN``    —— 【已停用，保留说明】旧的 accessToken 来源（环境变量单机单用户桩）。
                                  现改由内部平台登录链路 ``prism_ext/hzy.py::get_valid_access_token``
                                  按用户邮箱从加密托管的 fin_hzy_token 取有效令牌（过期自动刷新），
                                  不再读取该环境变量；取不到令牌则视为 hc 不可用（免积分放行）。
- ``HC_AGENT_ENABLED``         —— 总开关，默认 ``"true"``（仍需 ``HC_AGENT_BASE_URL`` 非空才生效）

注意事项（与文档 §7 一致）：秒级时间戳时差 ≤300s、nonce 每次不同、签名 body 字段集合必须
与实际请求体非空字段完全一致、数值以无小数点字符串参与签名。
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import uuid
from typing import Any

import requests

logger = logging.getLogger(__name__)

# 确保 .env（backend/.env）中的配置被加载，避免依赖导入顺序。
try:
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # noqa: BLE001 - dotenv 缺失时退化为仅读系统环境变量
    pass


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


class HCAgentConfig:
    """从环境变量读取的 hc-agent-manager 对接配置。"""

    def __init__(self) -> None:
        self.base_url: str = _env("HC_AGENT_BASE_URL", "").rstrip("/")
        self.client_id: str = _env("HC_AGENT_CLIENT_ID", "32")
        self.secret: str = _env("HC_AGENT_CLIENT_SECRET", "123456")
        # x-client-id 头使用与签名相同的 client_id（两者统一，不再单独配置主键 ID）。
        # 旧实现（已停用，仅保留源码）：从环境变量读取终端用户 accessToken（单机单用户桩）
        # self.access_token: str = _env("HC_AGENT_ACCESS_TOKEN", "")
        # 保留同名属性作为「运行时显式注入」口（如 scripts/test_hc_deduct.py），恒为空默认值；
        # 生产路径的令牌一律来自 prism_ext.hzy.get_valid_access_token(user_id)。
        self.access_token: str = ""
        self.enabled: bool = _env("HC_AGENT_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
        self.timeout_seconds: float = 10.0

    @property
    def active(self) -> bool:
        """仅当显式启用且配置了 Base URL 时才真正发起请求。"""
        return bool(self.enabled and self.base_url)


_config: HCAgentConfig | None = None


def get_hc_config() -> HCAgentConfig:
    global _config
    if _config is None:
        _config = HCAgentConfig()
    return _config


# ---------------------------------------------------------------------------
# 通用底层：call_open_api（复刻文档 §2.3）
# ---------------------------------------------------------------------------

def _stringify_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        import json

        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _sort_body_for_sign(body: dict[str, Any]) -> str:
    """剔除 null / 空字符串字段后，按 key 字典序拼接为 ``k1=v1&k2=v2``。"""
    parts: list[str] = []
    for key in sorted(body):
        value = body[key]
        if value is None:
            continue
        if isinstance(value, str) and value == "":
            continue
        parts.append(f"{key}={_stringify_value(value)}")
    return "&".join(parts)


def _sign(*, client_id: str, secret: str, timestamp: str, nonce: str, body: dict[str, Any]) -> str:
    """按文档 §2.2 计算 ``x-sign``。"""
    body_sorted = _sort_body_for_sign(body)
    raw = f"{client_id}|{secret}|{timestamp}|{nonce}|{body_sorted}"
    return hashlib.md5(raw.encode()).hexdigest()


class HCAgentAPIError(Exception):
    """hc 接口返回非 200，或签名 / 网络等失败。"""

    def __init__(self, code: Any, msg: str, *, data: Any = None, payload: Any = None) -> None:
        super().__init__(f"[{code}] {msg}")
        self.code = code
        self.msg = msg
        self.data = data
        # 原始响应体（dict），便于排查时核对平台完整回参
        self.payload = payload


def call_open_api(
    path: str,
    body: dict[str, Any],
    *,
    config: HCAgentConfig | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """通用底层：带 OAuth2 签名头的 POST，返回业务 ``data``。

    入参 ``path`` 只需传接口路径（如 ``/api/points/deduct``），完整 URL 由本方法
    用 ``config.base_url`` 拼接。复刻文档 ``call_open_api``：整理 body、按 key 字典序拼接、
    MD5 签名、发请求。统一响应体 ``code != 200`` 时抛 ``HCAgentAPIError``。

    ``extra_headers``：附加请求头（如本地未配 hosts 时用 IP 直连需手动带
    ``{"Host": "hc-agent.internal.example.com"}``），默认 None 不影响既有调用方。
    """
    cfg = config or get_hc_config()
    url = f"{cfg.base_url}{path}"
    ts = str(int(time.time()))
    nonce = str(uuid.uuid4())
    sign = _sign(client_id=cfg.client_id, secret=cfg.secret, timestamp=ts, nonce=nonce, body=body)
    headers = {
        "Content-Type": "application/json",
        "x-client-id": cfg.client_id,
        "x-timestamp": ts,
        "x-nonce": nonce,
        "x-sign": sign,
    }
    if extra_headers:
        headers.update(extra_headers)
    try:
        resp = requests.post(url, json=body, headers=headers, timeout=cfg.timeout_seconds)
    except requests.RequestException as exc:
        raise HCAgentAPIError("network_error", f"request failed: {exc}") from exc

    try:
        payload = resp.json()
    except ValueError:
        raise HCAgentAPIError(resp.status_code, f"non-json response: {resp.text[:200]}") from None

    if not isinstance(payload, dict) or payload.get("code") != 200:
        code = payload.get("code") if isinstance(payload, dict) else resp.status_code
        msg = payload.get("msg") if isinstance(payload, dict) else resp.text[:200]
        raise HCAgentAPIError(
            code,
            str(msg),
            data=payload.get("data") if isinstance(payload, dict) else None,
            payload=payload if isinstance(payload, dict) else None,
        )

    return payload.get("data") or {}


# ---------------------------------------------------------------------------
# 具体接口（上层，均调用 call_open_api）
# ---------------------------------------------------------------------------

class HCAgentClient:
    """hc-agent-manager 具体平台客户端：三个接口封装。"""

    def __init__(self, config: HCAgentConfig | None = None) -> None:
        self.config = config or get_hc_config()

    def authorize(
        self,
        *,
        grant_type: str,
        code: str | None = None,
        refresh_token: str | None = None,
    ) -> dict[str, Any]:
        """``POST /api/oauth2/authorize``：换取 / 刷新令牌。"""
        body: dict[str, Any] = {"grantType": grant_type}
        if code is not None:
            body["code"] = code
        if refresh_token is not None:
            body["refreshToken"] = refresh_token
        return call_open_api("/api/oauth2/authorize", body, config=self.config)

    def get_userinfo(
        self,
        *,
        access_token: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """``POST /api/oauth2/userinfo/by-token``：获取用户信息（含 remainingPoints）。"""
        body: dict[str, Any] = {}
        if access_token is not None:
            body["accessToken"] = access_token
        if user_id is not None and access_token is None:
            body["userId"] = user_id
        return call_open_api("/api/oauth2/userinfo/by-token", body, config=self.config)

    def deduct_points(
        self,
        *,
        access_token: str,
        consumed_points: int,
        session_id: str,
        consumed_tokens: int | None = None,
        token_model_type: str | None = None,
        request_id: str | None = None,
        conversation_name: str | None = None,
    ) -> dict[str, Any]:
        """``POST /api/points/deduct``：扣减积分并记录使用明细。"""
        body: dict[str, Any] = {
            "accessToken": access_token,
            "consumedPoints": int(consumed_points),
            "sessionId": session_id,
        }
        if consumed_tokens is not None:
            body["consumedTokens"] = int(consumed_tokens)
        if token_model_type is not None:
            body["tokenModelType"] = token_model_type
        if request_id is not None:
            body["requestId"] = request_id
        if conversation_name is not None:
            body["conversationName"] = conversation_name
        return call_open_api("/api/points/deduct", body, config=self.config)


# ---------------------------------------------------------------------------
# 业务便捷函数：供本项目已定义的扣减点调用
# ---------------------------------------------------------------------------

def _resolve_access_token(user: str, config: HCAgentConfig | None = None) -> str:
    """按用户解析终端用户在 hc 的有效 accessToken。

    令牌由内部平台登录链路（``prism_ext/hzy.py``）加密托管在 ``fin_hzy_token``，
    以本站用户 UUID 为主键；``get_valid_access_token`` 会在令牌临近过期时自动刷新，
    刷新也失效则返回 None（需重新授权）。此处取不到即返回空串，由上层降级为
    「hc 不可用 / 免积分放行」，不影响业务功能。

    注意：``hzy.py`` 顶层已 ``from app.gateway.hc_agent_client import ...``，
    故这里必须**函数内延迟导入**，避免模块加载期循环导入。

    旧实现（已停用，仅保留源码，不再读取环境变量）：
        def _resolve_access_token(user, config=None):
            # 单机单用户桩，直接从 HC_AGENT_ACCESS_TOKEN 读取
            return (config or get_hc_config()).access_token
    """
    try:
        from prism_ext.hzy import get_valid_access_token

        token = get_valid_access_token(user)
    except Exception:  # noqa: BLE001 - 令牌表未建 / hzy 未加载 / DB 异常一律按无令牌降级
        logger.debug("resolve hc accessToken failed for user=%s", user, exc_info=True)
        return ""
    if token:
        return token
    # 仅「运行时显式注入」的覆盖值（冒烟脚本会赋值）；不再来自任何环境变量/配置。
    return getattr(config or get_hc_config(), "access_token", "") or ""


def report_deduction(
    *,
    user: str,
    scene: str,
    cost: int,
    ref_id: str = "",
    remark: str = "",
    config: HCAgentConfig | None = None,
) -> bool:
    """向 hc 上报一次扣减（金额 = 项目已定义的 ``cost``）。

    返回是否真正发起了请求。任何异常都被吞掉并记录，绝不向上抛出。
    """
    cfg = config or get_hc_config()
    if not cfg.active:
        return False
    token = _resolve_access_token(user, cfg)
    if not token:
        logger.debug("hc deduction skipped: no access token for user=%s", user)
        return False

    client = HCAgentClient(cfg)
    try:
        client.deduct_points(
            access_token=token,
            consumed_points=cost,
            session_id=ref_id or user,
            request_id=ref_id or None,
            token_model_type=scene,
            conversation_name=remark or scene,
        )
        logger.info("hc deduction reported: user=%s scene=%s cost=%s ref=%s", user, scene, cost, ref_id)
        return True
    except HCAgentAPIError as exc:
        logger.warning("hc deduction failed: user=%s scene=%s [%s] %s", user, scene, exc.code, exc.msg)
        return False
    except Exception:  # noqa: BLE001 - 绝不影响本地扣减 / run 收尾
        logger.warning("hc deduction error: user=%s scene=%s", user, scene, exc_info=True)
        return False


def schedule_deduction(
    *,
    user: str,
    scene: str,
    cost: int,
    ref_id: str = "",
    remark: str = "",
) -> None:
    """后台线程异步上报扣减，避免阻塞本地扣减 / 接口响应。"""
    t = threading.Thread(
        target=report_deduction,
        kwargs={"user": user, "scene": scene, "cost": cost, "ref_id": ref_id, "remark": remark},
        daemon=True,
    )
    t.start()


# ---------------------------------------------------------------------------
# 严格扣减（主路径）：异常 / 非正确 code 直接抛错
# ---------------------------------------------------------------------------


class HCAgentDeductError(Exception):
    """hc 积分扣减失败。``status`` 为建议上报给前端的 HTTP 状态码。"""

    def __init__(self, message: str, *, code: Any = None, status: int = 400, payload: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        # 平台完整回参，便于排查 code=500 这类无细节的业务失败
        self.payload = payload


def _looks_like_insufficient(exc: HCAgentAPIError) -> bool:
    """粗略判断是否「积分/余额不足」类业务错误，用于映射到 402。"""
    text = f"{exc.code} {exc.msg}".lower()
    return any(k in text for k in ("余额不足", "积分不足", "点数不足", "insufficient", "not enough", "balance"))


def hc_ref_id(scene: str, ref_id: str) -> str:
    """Derive a short, stable hc ``requestId``/``sessionId`` from a business ref_id.

    hc rejects ids longer than ~50 chars with ``code=500 积分扣减失败，请稍后重试``
    while leaving the balance untouched. ``fin_chat_submission.id`` is a 64-char
    sha256, so chat_turn debits used to fail silently. Keep every derived id
    <= 32 chars (measured: 50 OK, 64 rejected):

    * non-empty ``ref_id`` -> deterministic digest, so retrying the same business
      request reuses the same hc-side id (idempotency-friendly);
    * empty ``ref_id`` -> a one-off random id, since no natural key exists.

    The original ref_id is still written to ``fin_credit_record`` for reconciliation.
    """
    prefix = (scene or "hc").replace("_", "")[:6]
    if ref_id:
        digest = hashlib.sha256(f"{scene}:{ref_id}".encode()).hexdigest()[:20]
        return f"{prefix}-{digest}"
    return f"{prefix}-{uuid.uuid4().hex[:20]}"


def deduct_via_hc(
    *,
    user: str,
    scene: str,
    cost: int,
    ref_id: str = "",
    remark: str = "",
    config: HCAgentConfig | None = None,
) -> dict[str, Any]:
    """同步调用 hc 扣减接口；任何失败（未启用 / 无 token / 异常 / code != 200）抛 ``HCAgentDeductError``。

    成功返回 hc 业务 ``data``。上层据此决定是否写入本地操作记录。
    ``ref_id`` 仅用于本地对账；发给 hc 的 requestId/sessionId 经 ``hc_ref_id``
    稳定短化（hc 拒绝超长 id），同一业务请求重放会复用同一个 hc id。
    """
    cfg = config or get_hc_config()
    if not cfg.active:
        raise HCAgentDeductError(
            "hc 积分服务未启用（请配置 HC_AGENT_BASE_URL 与 HC_AGENT_ENABLED=true）",
            status=503,
        )
    token = _resolve_access_token(user, cfg)
    if not token:
        raise HCAgentDeductError("未获取到 hc 用户 accessToken，无法扣减积分", status=401)
    client = HCAgentClient(cfg)
    hc_ref = hc_ref_id(scene, ref_id)
    try:
        return client.deduct_points(
            access_token=token,
            consumed_points=int(cost),
            session_id=hc_ref,
            request_id=hc_ref,
            token_model_type=scene,
            conversation_name=remark or scene,
        )
    except HCAgentAPIError as exc:
        status = 402 if _looks_like_insufficient(exc) else 502
        logger.warning(
            "hc deduct rejected scene=%s ref_id=%s hc_ref=%s code=%s payload=%s",
            scene, ref_id, hc_ref, exc.code, exc.payload,
        )
        raise HCAgentDeductError(
            f"hc 积分扣减失败：{exc.msg}", code=exc.code, status=status, payload=exc.payload
        ) from exc


def get_remaining_points(user: str = "", *, config: HCAgentConfig | None = None) -> int | None:
    """查询 hc 侧剩余积分（余额展示与本地流水 balance_after）。失败返回 None。

    hc 的 remainingPoints 实测返回数字字符串（如 "5994"），需兼容字符串；
    各失败分支记入日志，避免「未启用 / 无 token / 接口报错 / 解析失败」
    全部静默表现为 balance=null，无法区分是否真的调用了 hc。
    """
    cfg = config or get_hc_config()
    if not cfg.active:
        logger.debug("hc 未启用（base_url 为空或开关关闭），跳过余额查询")
        return None
    token = _resolve_access_token(user, cfg)
    if not token:
        logger.debug("hc accessToken 为空，跳过余额查询 user=%s", user)
        return None
    client = HCAgentClient(cfg)
    try:
        info = client.get_userinfo(access_token=token)
    except HCAgentAPIError as exc:
        logger.warning("hc userinfo 查询失败 user=%s [%s] %s", user, exc.code, exc.msg)
        return None
    rp = info.get("remainingPoints")
    if rp is None or isinstance(rp, bool):
        logger.warning("hc userinfo 缺少有效 remainingPoints user=%s value=%r", user, rp)
        return None
    try:
        return int(rp)
    except (TypeError, ValueError):
        logger.warning("hc remainingPoints 无法转为整数 user=%s value=%r", user, rp)
        return None
