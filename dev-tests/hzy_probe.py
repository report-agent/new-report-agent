"""内部平台对接前置探测脚本（独立运行，不依赖项目代码，不改任何现有逻辑）。

目的：在与内部平台联调前，用文档给的测试凭证（client_id=32 / secret=123456）直接验证：
  1. 凭证语义：x-client-id 头传 32 + 签名用 client_id="32"|secret="123456" 是否为正确组合
  2. 测试环境 Base URL：裸 IP <hc-agent-host> + Host 头 hc-agent.internal.example.com 是否可直连
  3. 时钟偏差：本机时间与服务器时间相差是否在 ±300 秒内
  4. 三个文档接口 + getAuthorizeCode 的路径是否存在、错误码形状与文档是否一致

原理：签名正确但 token/code 是伪造的 → 返回 invalid_or_expired_access_token 等业务错误
      签名组合错误 → 返回 invalid_signature。两种报文的区别恰好隔离"凭证语义"问题。

实测结论（2026-10-30）：
  - 必须带 Host 头（或绑 hosts 后用域名访问）：裸 IP 直接调全部 404（K8S ingress 按域名路由）
  - 签名组合正确：userinfo 返回 505 invalid_or_expired_access_token（验签已通过）
  - 时钟偏差 ≈ -1s，安全

用法：
  agent/backend/.venv/Scripts/python.exe dev-tests/hzy_probe.py
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import uuid
from email.utils import parsedate_to_datetime

import httpx

BASE = "http://<hc-agent-host>"  # 测试环境 IP（铜牛 K8S）
HOST_HEADER = "hc-agent.internal.example.com"  # ingress 路由所需的 Host（或本机 hosts 绑定后直接用域名）
ROW_ID = "32"  # x-client-id 请求头（已实测：凭证 32 即主键 ID）
CLIENT_ID = "32"  # 签名用 client_id 字符串（已实测：与主键同值）
SECRET = "123456"
FAKE_TOKEN = "probe-" + uuid.uuid4().hex[:16]  # 伪造 token：只用于区分签名/令牌两类报错


def sign_body(client_id: str, secret: str, body: dict) -> tuple[str, str, str]:
    """按文档 2.2 节算法返回 (timestamp, nonce, sign)。"""
    ts = str(int(time.time()))
    nonce = uuid.uuid4().hex
    body_sorted = "&".join(
        f"{k}={body[k]}"
        for k in sorted(body)
        if body[k] is not None and str(body[k]) != ""
    )
    raw = f"{client_id}|{secret}|{ts}|{nonce}|{body_sorted}"
    return ts, nonce, hashlib.md5(raw.encode("utf-8")).hexdigest()


def call(client: httpx.Client, path: str, body: dict | None, *, sign_ok: bool = True) -> httpx.Response:
    headers = {"Content-Type": "application/json"}
    if body is not None:
        ts, nonce, sig = sign_body(CLIENT_ID, SECRET, body)
        if not sign_ok:
            sig = "0" * 32
        headers.update({
            "x-client-id": ROW_ID,
            "x-timestamp": ts,
            "x-nonce": nonce,
            "x-sign": sig,
        })
    if body is None:
        return client.get(path, headers=headers)
    return client.post(path, json=body, headers=headers)


def show(label: str, resp: httpx.Response) -> None:
    try:
        text = json.dumps(resp.json(), ensure_ascii=False)
    except ValueError:
        text = (resp.text or "").strip()[:120] or "(空响应)"
    print(f"  [{label}] HTTP {resp.status_code} | {text}")


def main() -> int:
    # trust_env=False：内网地址不走系统代理；Host 头：ingress 按域名路由
    with httpx.Client(base_url=BASE, timeout=10, trust_env=False,
                      headers={"Host": HOST_HEADER}) as c:
        r0 = c.head("/")
        if "date" in r0.headers:
            skew = int(parsedate_to_datetime(r0.headers["date"]).timestamp() - time.time())
            print(f"[0] 时钟偏差 ≈ {skew}s（±300 内为安全）")

        print("[1] GET /api/oauth2/getAuthorizeCode?clientId=32&redirectUri=...&type=1（无登录态）")
        show("无登录态", c.get("/api/oauth2/getAuthorizeCode",
                               params={"clientId": ROW_ID, "redirectUri": "https://example.com/auth/hzy/callback", "type": "1"},
                               headers={"Host": HOST_HEADER}))

        print("[2] POST /api/oauth2/userinfo/by-token  坏签名（对照组：看 invalid_signature 形状）")
        show("坏签名", call(c, "/api/oauth2/userinfo/by-token", {"accessToken": FAKE_TOKEN}, sign_ok=False))

        print("[3] POST /api/oauth2/userinfo/by-token  好签名 + 假 token（核心：验签是否通过）")
        show("好签名", call(c, "/api/oauth2/userinfo/by-token", {"accessToken": FAKE_TOKEN}))

        print("[4] POST /api/oauth2/authorize  AUTHORIZATION_CODE + 假 code")
        show("假code", call(c, "/api/oauth2/authorize",
                            {"grantType": "AUTHORIZATION_CODE", "code": "probe-" + uuid.uuid4().hex[:8]}))

        print("[5] POST /api/points/deduct  好签名 + 假 token")
        show("假token", call(c, "/api/points/deduct", {
            "accessToken": FAKE_TOKEN, "consumedPoints": 1, "sessionId": "probe-" + uuid.uuid4().hex[:8],
        }))

    print("\n判读：")
    print("  - [3] invalid_or_expired_access_token / [4] invalid_or_expired_code / [5] invalid_token")
    print("    → 签名组合（x-client-id=32 且签名用 32|123456）全部正确，凭证语义问题消掉")
    print("  - agent_not_found 只有拿真实 accessToken（用户解析成功后）才会出现，需平台给测试账号")
    return 0


if __name__ == "__main__":
    sys.exit(main())
