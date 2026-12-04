# 本地开发与自测

命令默认在 `agent` 仓库根目录执行；后端实际运行工作目录为 `backend`。产品前端是相邻的 `news-report-agent-web`，不是本仓库 `frontend`。

## 准备配置

使用 Python 3.12、项目已安装的 `backend/.venv` 和前端依赖；新装后端依赖在 `backend` 执行 `uv sync --locked`。Windows 截图需要 Edge/Chrome，服务器镜像带 Chromium。

复制 `backend/.env.example` 到本地 `backend/.env`，只填写当前环境的地址与凭据：

```dotenv
GATEWAY_USER_REPOSITORY=prism_ext.user_repository:MySQLUserRepository
BUSINESS_DB_BACKEND=mysql
DB_HOST=<当前环境的MySQL地址>
DB_PORT=3306
DB_USER=<数据库账号>
DB_PASSWORD=<数据库密码>
DB_NAME=fin_daily_agent
DAILY_REPORT_SCHEDULER_ENABLED=false
```

`BUSINESS_DB_URL` 优先于 `ARTICLE_DB_URL`，两者都优先于分字段参数；存在旧 URL 时，只改 DB_NAME 不会改变连接目标。新产品账户仓储要求 MySQL `fin_daily_agent`，独立业务适配器可选 SQLite 不表示整套产品能按 SQLite 账户启动。

`.env.fin_daily_agent` 是历史准备文件，运行时不会按文件名自动选取。`prism_ext.server` 支持显式 `DEER_FLOW_ENV_FILE`；不要同时拼接多个环境的配置。JWT 密钥及平台令牌的环境差异见 [产品架构](FINANCIAL_DAILY_ARCHITECTURE.md)。

新环境先创建 fin_daily_agent 数据库，并赋予应用所需的初始化/读写权限；全新库由启动初始化创建业务表，或先审阅并执行 [DDL](../deploy/sql/fin_daily_agent.sql)。已有旧数据必须按迁移手册转换，不直接改库名启动。迁移产生的回执表与日常业务模型区分维护。

## 启动后端

Windows PowerShell：

```powershell
Set-Location C:\code\AI\agent\backend
$env:DAILY_REPORT_SCHEDULER_ENABLED = 'false'
.\start-backend.cmd
```

Linux 或容器内：

```bash
cd backend
DAILY_REPORT_SCHEDULER_ENABLED=false .venv/bin/python -m uvicorn prism_ext.server:app --host 127.0.0.1 --port 8001
```

使用产品包装入口 `prism_ext.server:app`，才能装配平台登录、分享、订阅和业务库启动验证。`config.yaml database.backend` 仍保留原生 sqlite；不要改为 mysql。业务模块改动需重启后端，技能文件按根 AGENTS 约定同步源目录与运行投影。

## 登录与前端

- 平台模式：后端 `HC_AGENT_LOGIN_ENABLED=true`，前端探测登录模式并使用平台授权回调；没有有效会话时提示从平台重新进入。
- 本地模式：后端关闭平台登录，前端 `.env.local` 配置 `VITE_ADMIN_USERNAME=admin` 和匹配的测试密码。迁入管理员已经存在，不需要重新初始化。
- 真正的空库：不会自动生成一个邮箱管理员；通过 `POST /api/v1/auth/initialize` 提交 `username/password`，只允许首次原子创建管理员。
- `HCZY_MOCK=true` 只供本机独立环境测试；它会走开户及令牌写入流程，共用测试库时不要开启。

```powershell
Set-Location C:\code\AI\news-report-agent-web
npm ci
npm run dev
```

Vite 的默认根路径是 `/`，复制的 `.env.example` 显式配置 `/daily-report/`；最终以 VITE_BASE_PATH 为准。代理转发 `/api`、`/share`，路径和来源规则见 [前端接入说明](../../news-report-agent-web/docs/INTEGRATION.md)。`VITE_*` 会进入构建产物，不能放数据库凭据或平台令牌。

## 选择验证范围

以下 PowerShell 命令在 `agent` 根目录执行，测试使用隔离数据与 mock 平台调用：

```powershell
$env:PYTHONPATH = 'backend'
$env:GATEWAY_USER_REPOSITORY = ''
.\backend\.venv\Scripts\python.exe -m pytest dev-tests/test_fin_daily_agent_runtime.py dev-tests/test_fin_daily_agent_migration.py dev-tests/test_template_consent.py dev-tests/test_share_layouts.py backend/tests/test_financial_subscription.py -q
```

GATEWAY_USER_REPOSITORY 的空覆盖仅用于独立测试进程，防止上游框架 fixture 从私有 dotenv 选到真实产品账户库；不能把它当作产品回退配置。产品启动入口会选择并验证无邮箱仓储。

| 改动 | 应运行的检查 |
| --- | --- |
| 用户模型、仓储、平台绑定、计费 UUID | 上述业务回归；鉴权和管理相关 `backend/tests/test_auth*.py`、`test_oidc_auth.py`、`test_user_preferences.py`、`test_admin_users_router.py`、`test_initialize_admin.py` |
| 通用存储包 | `backend/packages/storage-adapters/tests`；真实 MySQL 只用显式一次性测试库 |
| 日报预算、质量分 | `dev-tests/test_search_budget.py`、`dev-tests/test_article_quality.py`，不调用真实搜索验证恢复 |
| 产品前端 | `npm run test:chat-sync`、`test:markdown`、`test:article-time`、`test:native-share`、`npm run build` |
| 纯文档 | 相对链接、文件路径、代码块闭合、命令与实际实现的一致性 |

Linux 设置 `PYTHONPATH=backend` 后使用相应 `.venv/bin/python`。Windows Make 的 POSIX 前缀可能无法执行，可直接调用 pytest；记录实际执行范围，不把可选测试跳过写成全套验证通过。

## 真实 HTTP 冒烟边界

先查看 `/health/ready`，再用获准的测试管理员登录，检查 `/api/v1/auth/me`、资讯、日报、订阅、分享列表和展示历史。分享不存在/非本人时应返回 404。不要输出会话 Cookie、JWT、平台令牌或完整用户响应。

单独做启动冒烟时，为原生运行库设置独立 `config.yaml database.sqlite_dir` 和 `DEER_FLOW_HOME`，使用空闲端口，避免触发现有运行的启动恢复。只改 DEER_FLOW_HOME 不会自动改变写死在 YAML 的 sqlite_dir。结束后清理自己启动的进程，不停止原有 8001 服务。

接共享业务库只能执行授权范围内的只读冒烟；平台 mock、订阅修改、真实对话和生成会写数据，不能假装成无副作用测试。MySQL 字段只读核对、SQLite fixture 及真实 MySQL 并发验证分别记录。

## 常见定位

| 表现 | 先核对 |
| --- | --- |
| 启动提示必须使用 fin_daily_agent | GATEWAY_USER_REPOSITORY、实际 URL 的库名、旧邮箱字段，不能通过关检查绕过 |
| 用户名登录失败 | 使用 admin 而非旧邮箱；密码是否匹配当前环境的 MySQL 账户 |
| 平台令牌不能解密 | JWT 派生密钥是否保留；不同环境可让用户重新授权，不复制其他环境密钥兜底 |
| 403 / CSRF | Vite 原始来源转发、纯 origin 的 GATEWAY_CORS_ORIGINS、代理前缀 |
| 改提示词后行为不变 | 新建真正的后端线程，再查该用户长期记忆和技能运行投影 |
| 断流后已有结果不见 | 观察原 run 和同步结果，不用新 request_id 重发生成 |
