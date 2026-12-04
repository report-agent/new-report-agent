"""内部平台授权码换令牌 + 拉用户信息（一键脚本，联调用）。

用途：拿到内部平台技术发的授权码（90 秒有效、一次性）后，立刻换出真实
accessToken/refreshToken 并拉取用户信息——即"半端到端"验证，不依赖任何后端开发。

用法：
  agent/backend/.venv/Scripts/python.exe dev-tests/hzy_exchange.py <授权码>

前置：授权码由内部平台侧在【测试环境】用测试账号登录态调用
      GET /api/oauth2/getAuthorizeCode?clientId=32&redirectUri=http://<your-server-ip>:8080/auth/hzy/callback&type=1
      获得（接口必须平台用户登录态，我们本地无法自调——已实测公网门户无此 API 路径）。
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import uuid

import httpx

BASE = "http://<hc-agent-host>"
HOST_HEADER = "hc-agent.internal.example.com"  # ingress 按域名路由，实测必须带
ROW_ID = "32"
CLIENT_ID = "32"
SECRET = "123456"


def signed_post(client: httpx.Client, path: str, body: dict) -> dict:
    ts = str(int(time.time()))
    nonce = uuid.uuid4().hex
    body_sorted = "&".join(
        f"{k}={body[k]}"
        for k in sorted(body)
        if body[k] is not None and str(body[k]) != ""
    )
    raw = f"{CLIENT_ID}|{SECRET}|{ts}|{nonce}|{body_sorted}"
    sign = hashlib.md5(raw.encode("utf-8")).hexdigest()
    resp = client.post(path, json=body, headers={
        "x-client-id": ROW_ID,
        "x-timestamp": ts,
        "x-nonce": nonce,
        "x-sign": sign,
    })
    try:
        return resp.json()
    except ValueError:
        return {"http_status": resp.status_code, "raw": resp.text[:200]}


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python dev-tests/hzy_exchange.py <授权码>")
        return 1
    code = sys.argv[1].strip()
    print(f"授权码: {code[:6]}...{code[-4:]}（90 秒一次性，过期请让对方重发）\n")

    with httpx.Client(base_url=BASE, timeout=15, trust_env=False,
                      headers={"Host": HOST_HEADER}) as client:
        print("[1/2] POST /api/oauth2/authorize  (AUTHORIZATION_CODE)")
        auth = signed_post(client, "/api/oauth2/authorize",
                           {"grantType": "AUTHORIZATION_CODE", "code": code})
        print(json.dumps(auth, ensure_ascii=False, indent=2))

        token = (auth.get("data") or {}).get("accessToken") if isinstance(auth.get("data"), dict) else None
        if auth.get("code") != 200 or not token:
            print("\n换令牌失败（授权码无效/过期/已用，或 redirectUri 未登记）——把上面的报错发给内部平台技术。")
            return 2

        print("\n[2/2] POST /api/oauth2/userinfo/by-token")
        info = signed_post(client, "/api/oauth2/userinfo/by-token", {"accessToken": token})
        print(json.dumps(info, ensure_ascii=False, indent=2))

        if info.get("code") == 200:
            data = info.get("data") or {}
            print("\n=== 联调成功：用户体系链路已打通 ===")
            print(f"  用户 id:        {data.get('id')}")
            print(f"  昵称:           {data.get('nickname')}")
            print(f"  手机号:         {data.get('phone')}")
            print(f"  剩余积分:       {data.get('remainingPoints')}")
            print(f"  accessToken:    {str(token)[:12]}...（14 天有效，已验证可用）")
            print("\n下一步：把 accessToken/refreshToken 存入 exchange 接口流程即可接入系统（开发任务 3）。")
        return 0


if __name__ == "__main__":
    sys.exit(main())
