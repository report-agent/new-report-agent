# 财经日报 AI 智能体

以对话方式生成、订阅、分享财经日报的产品。基于字节跳动开源框架
[deer-flow](https://github.com/bytedance/deer-flow)（LangGraph 智能体运行时）搭建，
接入实时财经搜索与 DeepSeek 大模型。本仓库包含**后端服务与智能体技能**；
前端在独立仓库 [news-report-agent-web](https://github.com/report-agent/news-report-agent-web)（Vue 3 + TypeScript + Vite）。

> **配置说明**：文档与示例配置中的 `*.internal.example.com`、`<prism-search-host>` 等均为
> 占位符，部署时请替换为真实地址。密钥、令牌、`.env`、`config.yaml` 一律不入库，配置模板见
> [backend/.env.example](backend/.env.example)、[compose.env.example](compose.env.example)
> 与 [config.example.yaml](config.example.yaml)。

## 产品能力

| 能力 | 说明 |
| --- | --- |
| 对话生成日报 | 会话内实时检索财经资讯 → 分类总结（表格+点评）→ 用户确认 → 模板选择 → 生成分享页 |
| 分享页与截图 | 8 款内置版式 + 自定义配色；HTML 分享链接、高清长图、每页专属二维码 |
| 定时早/午/晚报 | 早报 07:40 / 午报 11:40 / 晚报 17:40 采集；分类日报在公共采集入库后立即选稿，候选不足时按分类定向补抓 |
| 个人订阅 | 登录用户按栏目 × 场次订阅，到点组装个人快照；未订阅用户阅读公共日报 |
| 服务器时间闸门 | 未到获取时间的场次禁止生成（REST 与对话工具双重拦截），杜绝"上午出晚报"的空壳内容 |
| 资讯入库流水线 | 搜索 → URL 哈希 + 标题双重查重 → 大模型改写（标题/摘要/正文）→ 业务数据库 |
| 对话体验 | SSE 逐字流式、分步进度、确认卡片、模板卡片分批浏览、联想问题；支持跨设备会话同步与断流恢复 |
| 访问统计 | 分享页微信授权访问、逐访客阅读明细、点击统计与积分解锁 |

## 技术栈与架构

- **后端**：Python 3.12 + FastAPI Gateway + LangGraph 运行时（deer-flow harness）
- **存储**：统一存储适配层（[deerflow-storage-adapters](backend/packages/storage-adapters/README.md)），
  内置 MySQL / SQLite 方言；产品账户与业务数据使用 MySQL，框架运行时数据使用原生 SQLite
- **技能**：`skills/public/financial-daily/` 驱动对话编排（检索纪律、确认卡片、模板选择、联想问题）
- **截图**：Playwright 驱动本机 Edge/Chrome，超长内容自动分段拼接
- **前端**：独立 Vue 3 H5（见前端仓库）

```
.
├─ backend/                  后端服务（FastAPI Gateway，:8001）
│  ├─ app/gateway/           网关（对话 SSE、线程、鉴权）
│  ├─ prism_ext/             ★ 本项目业务扩展包
│  │  ├─ daily_report.py     采集分类流水线、场次状态、预算与调度
│  │  ├─ share.py / share_layouts.py   分享页、截图与动态版式（模板在 share_templates/）
│  │  ├─ ingest.py           资讯改写入库
│  │  ├─ credits.py          积分账本与模板订单计费
│  │  ├─ conversations.py    展示历史持久化与游标分页
│  │  └─ server.py           网关包装：/share 公开页、/api/share、/api/articles、/api/reports
│  ├─ packages/storage-adapters/  独立通用存储包（deerflow_storage）
│  └─ .env.example           配置模板（真实 .env 不入库）
├─ skills/public/financial-daily/   ★ 财经日报技能（对话行为编排）
├─ config.example.yaml       框架配置模板（模型注册、工具注册）
├─ docs/                     产品架构与专题文档
└─ dev-tests/                开发期回归脚本
```

## 快速开始

环境要求：Python 3.12+、Node.js 20.19+（前端）、Edge 或 Chrome（截图用）。

```powershell
# 1. 配置后端密钥
cd backend
cp .env.example .env      # 填写 DEEPSEEK_API_KEY、PRISM_SEARCH_*、数据库等配置

# 2. 启动后端（:8001）
uv sync --locked
uv run --no-sync python -m uvicorn prism_ext.server:app --host 127.0.0.1 --port 8001

# 3. 启动前端（另一仓库）
cd ../../news-report-agent-web
npm ci
npm run dev
```

空库通过 `POST /api/v1/auth/initialize` 原子创建首个管理员账户。
详细步骤见 [本地开发指南](docs/LOCAL_DEVELOPMENT.md)。

## 配置（backend/.env）

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` / `DEEPSEEK_API_URL` / `DEEPSEEK_MODEL` | ✅ | 大模型 Key、端点与模型名（对话 + 改写共用） |
| `PRISM_SEARCH_BASE_URL` / `PRISM_SEARCH_TOKEN` | ✅ | 实时搜索服务地址与 Bearer Token |
| `PRISM_SEARCH_CIRCUIT_SECONDS` | | 搜索报错后的进程内冷却秒数，默认 600 |
| `DAILY_REPORT_SCHEDULER_ENABLED` | | 日报定时调度开关，默认 false；多机共库通过 MySQL 命名锁互斥 |
| `DAILY_REPORT_MAX_ATTEMPTS / DAILY_REPORT_RETRY_SECONDS` | | 每场每天生成尝试上限 / 重试间隔，默认 2 / 600，计数持久化 |
| `SHARE_BASE_URL` | | 分享链接对外地址（二维码与分享 URL 的前缀） |
| `WECHAT_APP_ID / WECHAT_APP_SECRET / WECHAT_STATE_SECRET` | 微信授权时 | 服务号网页授权凭证与签名密钥，仅后端配置 |
| `GATEWAY_CORS_ORIGINS` | | 允许的前端来源（逗号分隔，纯 origin） |
| `GATEWAY_USER_REPOSITORY` | | 账户仓储注入，产品为 `prism_ext.user_repository:MySQLUserRepository` |
| `BUSINESS_DB_BACKEND` | | 业务库后端：`mysql`；显式 SQLite 仅用于隔离测试 |
| `DB_HOST / DB_PORT / DB_USER / DB_PASSWORD / DB_NAME` | MySQL 时 | 业务库连接参数；也可用 `BUSINESS_DB_URL` 连接串 |
| `OBS_ENABLED` 及 `OBS_*` | | 分享长图对象存储上传；开启后上传失败会明确报错 |

完整注释见 [backend/.env.example](backend/.env.example)。

## REST API 概览

| 接口 | 说明 |
| --- | --- |
| `POST /api/share/generate` | 按所选文章生成分享页 + 截图，支持模板与计费参数 |
| `GET /api/share/list` · `GET /api/share/{id}/stats` | 分享记录与访问统计（仅分享人本人） |
| `POST /api/share/{id}/unlock` | 分享统计积分解锁（单次当日 / 当日通票） |
| `GET /api/reports/today` | 今日日报卡片（按订阅过滤，未订阅返回公共分类日报） |
| `POST /api/reports/generate` | 手动生成某期日报（受时间闸门约束） |
| `GET/PUT/DELETE /api/reports/subscriptions` | 栏目 × 场次订阅管理 |
| `POST /api/articles/ingest` · `GET /api/articles` | 资讯入库与文章库查询 |
| `GET /api/conversations` 系列 | 展示历史会话列表与轮次游标分页 |
| `GET /share/{id}` · `/share/{id}.png` · `/share/{id}/article/{aid}` | 公开分享页、长图与站内资讯详情（免登录） |

业务 API 需登录（Cookie + CSRF 或会话 Bearer）；分享页等公开入口按路由白名单放行，
分享人本人访问不计入点击统计。

## 对话交互契约

技能 `skills/public/financial-daily/SKILL.md` 驱动对话流程，其中三个结构化输出块是
前后端渲染契约，修改格式必须两端同步：

- ` ```template-options `：触发模板选择卡片
- ` ```share-confirm `：触发分享确认卡片（块内容留空）
- ` ```suggest-options `：联想问题（纯字符串 JSON 数组）

生成/更换分享页一律复用已保存草稿（`use_saved_draft`），不重新检索；
自定义配色必须同时传 `custom_theme`。

## Docker 部署

> 完整部署手册（镜像构建、升级回滚、故障排查）：[deploy/DEPLOYMENT.md](deploy/DEPLOYMENT.md)

两个镜像：后端（Python 3.12 + uv 锁定安装 + Chromium 截图 + 中文字体）与
前端（Node 构建 dist + Nginx 托管/反代）。两个仓库需检出到同一父目录
（compose 中 web 服务的构建上下文是 `../news-report-agent-web`）。

```bash
cp compose.env.example .env   # 填 SHARE_BASE_URL、VITE_ADMIN_PASSWORD 等
docker compose up -d --build
```

首次启动后管理员初始密码在数据卷 `backend/.deer-flow/admin_initial_credentials.txt`。

## 文档导航

- [产品架构与身份/数据边界](docs/FINANCIAL_DAILY_ARCHITECTURE.md)
- [本地启动、自测与排障](docs/LOCAL_DEVELOPMENT.md)
- [MySQL 迁移手册](deploy/MYSQL_MIGRATION.md) 与 [运维手册](deploy/OPERATIONS.md)
- [协作指南（AGENTS.md）](AGENTS.md) · [后端框架指南](backend/AGENTS.md)

## 开发

- 后端改动 `prism_ext/` 后需重启服务；SKILL.md 改动即时生效（Agent 每轮重新读取）
- 业务回归：`dev-tests/test_mysql_business.py`、`dev-tests/test_interaction_revision.py`、`dev-tests/test_share_layouts.py`
- 通用存储包单测见 [包内 README](backend/packages/storage-adapters/README.md)
- 提交前请确认未引入真实密钥与内网地址

## License

[MIT](LICENSE)
