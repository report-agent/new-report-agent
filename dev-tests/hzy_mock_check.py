"""内部平台 mock 登录本地回归（TestClient 进程内跑，不碰网络/平台）。

验证 HCZY_MOCK=true 时 exchange 的本地闭环（与真实链路共用同一套开户/落库/签会话代码）：
  1. config：enabled=true 且 mock=true（前端据此显示"(模拟)"标签）
  2. exchange（mock:张三:13800138000）→ 200 + 会话 Cookie，档案昵称/手机号取自授权码
  3. 同码二次 exchange → 同一本地用户（幂等：同码=同用户，重复登录不重复开户）
  4. 不同码 → 不同用户（可测多用户隔离）
  5. 带 Cookie 拉 profile → 缓存快照 + mock 标记

注意：
  - 进程内强制 HCZY_MOCK=true（load_dotenv 不覆盖已有环境变量，先设后导入即可生效）
  - 会读写本地 MySQL（fin_hzy_token / fin_user）：产生的 mock 用户
    均在 hzy_<id>@hzy.example.com 命名空间，不影响真实数据；需要本地 MySQL 已启动
  - 真实链路（HCZY_MOCK=false + 真实/假授权码打测试环境）不在本脚本范围，见手册矩阵第 3 项

用法：
  agent/backend/.venv/Scripts/python.exe dev-tests/hzy_mock_check.py
"""

from __future__ import annotations

import os
import sys

# 必须在导入 prism_ext.server 之前设置：hzy.py 在导入时读环境常量
os.environ["HC_AGENT_LOGIN_ENABLED"] = "true"
os.environ["HCZY_MOCK"] = "true"

# 脚本从任意 cwd 运行均可导入 backend/ 下的 prism_ext（python script.py 的 sys.path[0] 是脚本目录）
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from prism_ext.server import app  # noqa: E402  (导入即注册全部路由，含 hzy)

CODE_A = "mock:张三:13800138000"
CODE_B = "mock:李四:13900000002"

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {label}" + (f" | {detail}" if detail else ""))
    if not ok:
        failures.append(label)


def main() -> int:
    # with 形式触发 lifespan：完成 init_engine_from_config 等启动（与 uvicorn 真实启动一致）
    with TestClient(app) as client:
        return _run(client)


def _run(client: TestClient) -> int:
    print("[1] GET /api/v1/auth/hzy/config")
    r = client.get("/api/v1/auth/hzy/config")
    data = r.json().get("data", {})
    check("config 可访问", r.status_code == 200)
    check("enabled=true", data.get("enabled") is True, f"data={data}")
    check("mock=true", data.get("mock") is True)

    print("[2] POST /api/v1/auth/hzy/exchange（mock:张三）")
    r = client.post("/api/v1/auth/hzy/exchange", json={"code": CODE_A})
    body = r.json()
    profile = (body.get("data") or {}).get("profile") or {}
    check("exchange 200", r.status_code == 200, f"HTTP {r.status_code} {str(body)[:120]}")
    check("下发会话 Cookie", "access_token" in r.cookies, str(dict(r.cookies)))
    check("昵称取自授权码", profile.get("nickname") == "张三", f"nickname={profile.get('nickname')}")
    check("手机号取自授权码", profile.get("phone") == "13800138000", f"phone={profile.get('phone')}")
    user_id_a = ((body.get("data") or {}).get("user") or {}).get("id", "")
    check("本站用户 UUID", len(user_id_a) == 36, user_id_a)

    print("[3] 同码二次 exchange（幂等）")
    r2 = client.post("/api/v1/auth/hzy/exchange", json={"code": CODE_A})
    user_id_a2 = ((r2.json().get("data") or {}).get("user") or {}).get("id", "")
    check("同码=同用户", r2.status_code == 200 and user_id_a2 == user_id_a, f"{user_id_a2} vs {user_id_a}")

    print("[4] 不同码 → 不同用户")
    r3 = client.post("/api/v1/auth/hzy/exchange", json={"code": CODE_B})
    user_id_b = ((r3.json().get("data") or {}).get("user") or {}).get("id", "")
    check("异码=异用户", r3.status_code == 200 and user_id_b and user_id_b != user_id_a, f"{user_id_b} vs {user_id_a}")

    print("[5] GET /api/v1/auth/hzy/profile（带张三会话）")
    r4 = client.get("/api/v1/auth/hzy/profile", cookies={"access_token": r.cookies.get("access_token", "")})
    pdata = r4.json().get("data", {})
    check("profile 200", r4.status_code == 200, f"HTTP {r4.status_code} {r4.text[:120]}")
    check("回缓存快照", (pdata.get("profile") or {}).get("nickname") == "张三")
    check("mock 标记", pdata.get("mock") is True, f"data={pdata}")

    print("[6] 未登录 profile 应 401（会话校验仍在）")
    client.cookies.clear()  # TestClient 跨请求共享 cookie jar，先清掉张三的会话再测无登录态
    r5 = client.get("/api/v1/auth/hzy/profile")
    check("无会话 401", r5.status_code == 401, f"HTTP {r5.status_code}")

    print()
    if failures:
        print(f"结果：{len(failures)} 项失败 → {failures}")
        return 1
    print("结果：全部通过 ✔（mock 登录链路与真实链路共用同一套开户/落库/签会话代码）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
