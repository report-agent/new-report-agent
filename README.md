# 财经日报 AI 智能体

以对话方式生成、订阅、分享财经日报的产品。基于字节跳动开源框架
[deer-flow](https://github.com/bytedance/deer-flow)（LangGraph 智能体运行时）搭建，
接入内部 Prism 实时搜索与 DeepSeek 大模型，本仓库包含**后端服务与智能体技能**；
前端在独立仓库 [news-report-agent-web](https://github.com/report-agent/news-report-agent-web)（Vue 3 + TypeScript + Vite）。

> **开源说明**：本仓库为公开镜像。文档与示例配置中的 `*.internal.example.com`、
> `<prism-search-host>`、`<your-server-ip>` 等均为占位符，部署时请替换为真实地址；
> 真实密钥、令牌、`.env`、`config.yaml` 一律不入库，配置模板见
> [backend/.env.example](backend/.env.example)、[compose.env.example](compose.env.example)
> 与 [config.example.yaml](config.example.yaml)。

## 产品能力

| 能力 | 说明 |
| --- | --- |
| 对话生成日报 | 会话内实时检索财经资讯 → 分类总结（表格+点评）→ 用户确认 → 模板选择 → 生成分享页 |
| 分享页与截图 | 8 款独立版式（经典蓝白/暗夜终端/杂志早报/极简商务/紫色幻彩/翠绿清新/商务深蓝/中国红）+ 自定义配色；HTML 分享链接、完整高清长图、每页专属二维码 |
| 定时早/午/晚报 | 早报 07:40 获取 / 08:00 推送，午报 11:40 / 12:00，晚报 17:40 / 18:00；三场公共日报始终生成。分类日报在公共采集入库后立即选稿，候选不足 3 篇时按分类和场次定向补抓，达到 3 篇或搜索报错即停止；30 秒状态循环不重复重建。登录用户可按栏目与场次保存个人订阅，07:50/11:50/17:50 组装个人快照；未订阅用户阅读公共日报 |
| 服务器时间闸门 | 未到获取时间的场次禁止生成（REST 与对话工具双重拦截），杜绝"上午出晚报"的空壳内容 |
| 洗稿入库（内部流水线） | 搜索 → URL 哈希 + 近 7 天标题双重查重 → DeepSeek 改写（标题/摘要/正文）→ 配置的业务数据库（当前 MySQL） |
| 日报联动入库 | 每场公共采集先将本期窗口资讯轻量入库（标题/摘要/出处，不重复洗稿），再立即分类选稿，首页宏观/银行/基金/证券四分类卡片的数据来源；纯行情页/走势图自动过滤 |
| 对话体验 | SSE 逐字流式、分步进度（检索结果可展开、空结果步骤隐藏）、确认卡片、模板卡片分批浏览、联想问题（按场次时间动态推荐） |

交互补充（2026-10-29）：订阅/分享记录采用独立大触控入口；日报在站内阅读并可复制分享链接、
查看/保存分享长图，资讯详情不提供分享操作。会话展示历史独立持久化到业务数据库，默认加载
最近 10 轮，向上滚动按页补载，也可切换历史会话；模型上下文压缩不影响展示记录。

模板生成费用：经典蓝白、杂志早报、极简商务免费；其余五款及自定义风格每次生成 5 积分。
收费前确认，后端请求去重并在成功后扣分，生成或 OBS 上传失败不预扣模板积分；免费模板和模板选择
操作不额外收取对话积分，普通 AI 问答仍遵循原计费规则。
配置 `OBS_ENABLED=true` 后，长图上传到 OBS 并返回公开图片地址，上传失败会明确报错。

财经业务通过统一存储适配层访问数据库，通用包内置 **MySQL / SQLite** 方言；当前产品账户和业务统一使用 MySQL。
日报正常三场搜索请求为 5/4/4 次，共 13 次；搜索失败即停止本期剩余关键词，避免继续消耗。
每场每天默认最多两次生成尝试，计数与搜索检查点保存在业务库，重启、手动触发或换入口均不清零。
公共采集重试复用搜索检查点，分类选稿失败从已入库内容续跑；分享出图/上传为独立流程。升级前已失败的旧记录保守停止当日重搜。
财经业务通过统一存储适配层访问数据库，内置 **MySQL / SQLite** 两个可切换后端。
日报主检索与分类补抓关键词保存在 `fin_report_config`，默认三场主检索为 5/4/4 次，共 13 次；搜索失败即停止本期剩余关键词，避免继续消耗。
每场每天默认最多两次生成尝试，场次状态、计数与搜索检查点统一保存在 `fin_day_report`，重启、手动触发或换入口均不清零。
分类选稿失败后重试复用已有检索结果；修改关键词会重建检索内容检查点，但不会重置尝试次数。`daily_report.py` 只保留当前场次模型、状态预算、检查点和订阅工具，不做历史状态迁移。
2026-11-02 搜索服务 HTTP 500 的原因已由负责人确认：上游代理额度耗尽。此前日报的持续失败
重试放大了无效请求；恢复代理额度后仍应保留预算、冷却及结果复用保护，不通过循环搜索验证恢复。
通用实现已独立为 [deerflow-storage-adapters](backend/packages/storage-adapters/README.md)
工作区包，可脱离财经项目安装。它只处理显式连接配置、会话/事务生命周期及方言适配；
`prism_ext` 负责将业务环境变量转换成配置，保留业务模型、旧数据导入和表结构兼容逻辑。
当前部署明确使用 `BUSINESS_DB_BACKEND=mysql`：资讯、三场日报、积分账本、会话展示历史、
模板订单、订阅开关共用 `DB_HOST / DB_PORT / DB_USER / DB_PASSWORD / DB_NAME`，也支持
`BUSINESS_DB_URL`（兼容 `ARTICLE_DB_URL`）。配置缺失或连接失败会阻止启动，不会自动回退 SQLite。
通用业务适配器保留显式 SQLite 隔离测试路径；新版产品账户仓储仍要求 MySQL fin_daily_agent。
原洗稿库已有的 `fin_article` 保留，补充 agent 所需元数据字段；MySQL 长正文及会话 JSON 使用
长文本类型。旧数据迁移与配置见 [MySQL 迁移手册](deploy/MYSQL_MIGRATION.md)。

## 当前账户与存储（2026-11-10）

测试服务已发布后端 `df0637a`、前端 `2a80ceb`，账户及业务库已切换为 **fin_daily_agent**。各环境使用相同库名，通过服务器地址隔离；后续版本以服务器 release.txt 和容器 revision 为准。

| 数据 | 权威来源 |
| --- | --- |
| 产品账户、平台绑定、偏好、业务归属 | MySQL fin_user，内部 UUID 关联；平台身份按 `(platform, external_user_id)` 唯一绑定 |
| 资讯、日报、订阅、分享、展示历史、计费回执 | MySQL fin_daily_agent |
| 手机号授权、积分余额与实际扣减 | 内部平台平台；本地不维护余额表 |
| AI 线程、运行与模型检查点 | deer-flow 原生 SQLite；不能配置 database.backend=mysql |
| 用户长期记忆与检索 | 文件事实源 + SQLite FTS5 派生索引 |

产品用户仓储通过 `GATEWAY_USER_REPOSITORY=prism_ext.user_repository:MySQLUserRepository` 注入，连接失败不回退 SQLite 账户。Redis 尚未接入。旧展示历史、旧运行未复制进新 MySQL；测试服原运行挂载和 JWT 密钥继续保留。

本地管理员以用户名 **admin** 登录，仅供调试和账户管理；普通用户走平台手机号授权，不生成合成邮箱。平台令牌仅后端加密托管，浏览器 Bearer 是本站 JWT。

## 文档导航

从 [阅读导航](docs/README.md) 进入；常用说明：

- [产品架构与身份/数据边界](docs/FINANCIAL_DAILY_ARCHITECTURE.md)
- [本地启动、自测与排障](docs/LOCAL_DEVELOPMENT.md)
- [当前迁移手册](deploy/MYSQL_MIGRATION.md) 与 [新库迁移记录](docs/FIN_DAILY_AGENT_MIGRATION.md)
- [运维与回滚](deploy/OPERATIONS.md)、[Jenkins 独立发布](deploy/jenkins/README.md)
- [已完成的测试服发布记录](docs/RELEASE_20261110.md)

## 快速开始

环境要求：Python 3.12+（依赖已安装在 `backend/.venv`）、Edge 或 Chrome（截图用）。

首页采用蓝白淡紫主题，保留顶部助手图、日报订阅、分享入口、三场日报与四类快讯。
App 内嵌 H5 不显示底部导航，通过顶栏菜单、订阅记录和分享记录进入对应页面。
分享二维码使用 `SHARE_BASE_URL` 生成；手机扫码需将该配置设为手机可访问的服务地址。
截图使用 Playwright 驱动已安装的 Edge/Chrome，超长内容自动分段拼接。

```powershell
# 1. 配置密钥
cd backend
cp .env.example .env      # 仅首次复制，不覆盖已有 env；填写当前环境配置
# 当前部署：BUSINESS_DB_BACKEND=mysql，并配置 DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME
# 本地若共用测试服业务库：DAILY_REPORT_SCHEDULER_ENABLED=false，避免重复调度

# 2. 启动后端（:8001）
.\start-backend.cmd
# 或：.venv/Scripts/python.exe -m uvicorn prism_ext.server:app --host 127.0.0.1 --port 8001

# 3. 启动前端（另一个仓库 news-report-agent-web）
cd ../../news-report-agent-web
npm ci
npm run dev
```

迁入的管理员账户已经存在，前端 `.env.local` 使用 `VITE_ADMIN_USERNAME=admin` 与匹配的获准测试密码。真正空库不会自动生成邮箱管理员，通过 `POST /api/v1/auth/initialize` 提交 `username/password` 原子创建首个管理员。首次配置和 Windows 命令详见 [本地开发指南](docs/LOCAL_DEVELOPMENT.md)。

## 目录结构

```
.
├─ backend/                  后端服务（FastAPI Gateway，:8001）
│  ├─ app/gateway/           deer-flow 原生网关（对话 SSE、线程、鉴权）
│  ├─ prism_ext/             ★ 本项目扩展包
│  │  ├─ identity.py / user_repository.py  无邮箱账户及用户仓储
│  │  ├─ hzy.py              平台授权、资料及令牌托管
│  │  ├─ business_db.py      共享模型、会话及业务表初始化
│  │  ├─ database_providers.py  业务环境配置与通用存储适配器桥接
│  │  ├─ conversations.py   展示历史持久化与游标分页（独立于模型 checkpoint）
│  │  ├─ credits.py         积分账本及模板订单计费
│  │  ├─ obs_storage.py     分享长图 OBS 上传
│  │  ├─ share_layouts.py   动态版式与二维码；模板在 share_templates/
│  │  ├─ tools.py            web_search 工具 → Prism 实时搜索
│  │  ├─ share.py            分享页/截图 + 草稿（save_report_draft / create_share_report）
│  │  ├─ ingest.py           洗稿入库（ingest_financial_news）
│  │  ├─ daily_report.py     ★ 采集分类流水线、场次模型、状态预算/checkpoint、调度与订阅工具
│  │  └─ server.py           网关包装：/share/{id} 公开页、/api/share、/api/articles、/api/reports
│  ├─ .env                   真实密钥（不入库）；模板见 .env.example
│  ├─ scripts/migrate_fin_daily_agent.py  当前新库首次迁移（默认预演）
│  ├─ packages/storage-adapters/  独立通用存储包（deerflow_storage）及隔离测试
│  └─ .deer-flow/            运行时数据（分享页产物、技能视图、凭证文件；不入库）
├─ skills/public/financial-daily/   ★ 财经日报技能（对话行为编排，改完需同步到 backend/.deer-flow/skills_view/）
├─ config.yaml               框架配置（模型注册、工具注册）
├─ frontend/                 deer-flow 原生前端（本项目未使用，产品前端在 news-report-agent-web）
├─ docs/                     文档与产品原型（prototype.html）
└─ dev-tests/                开发期测试脚本（截图等产物不入库）
```

## 配置（backend/.env）

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | ✅ | 大模型 Key（对话 + 洗稿共用） |
| `PRISM_SEARCH_BASE_URL` | ✅ | 测试服 `http://<prism-search-host>:8081`；生产服 `http://prism-search.internal.example.com` |
| `PRISM_SEARCH_TOKEN` | ✅ | 搜索服务 Bearer Token |
| `PRISM_SEARCH_CIRCUIT_SECONDS` | | 搜索报错后的进程内冷却秒数，默认 600，期间不请求上游 |
| `DAILY_REPORT_SCHEDULER_ENABLED` | | 默认 false；多机共库可显式开启，MySQL 命名锁保证同一拍和同场次仅一个实例执行；本地保持关闭 |
| `DAILY_REPORT_MAX_ATTEMPTS / DAILY_REPORT_RETRY_SECONDS` | | 每场每天总生成尝试次数 / 人工重试最小间隔，默认 2 / 600；计数持久化，不会自动定期重试 |
| `DEEPSEEK_API_URL` / `DEEPSEEK_MODEL` | | 洗稿模型端点与模型名（默认 deepseek-flash） |
| `SHARE_BASE_URL` | | 分享链接对外地址，生产改为公网/内网域名 |
| `WECHAT_APP_ID / WECHAT_APP_SECRET` | 微信授权时 | 服务号网页授权凭证，仅后端配置；启用 `snsapi_userinfo` 获取访客头像昵称；微信内未授权分享页和资讯详情页锁定首屏，非微信环境在底部 20% 屏高保留透明度 0.5、背景模糊 14px 的复制链接引导遮罩，上方额外增加 64px 同步渐隐段 |
| `WECHAT_STATE_SECRET` | | 授权 state 和访客 Cookie 的独立随机签名密钥；未配置时使用 AppSecret |
| `WECHAT_OAUTH_CALLBACK_URL` | | 优先作为微信回跳前缀并自动追加 `share/{share_id}`，也可显式包含 `{share_id}`；默认使用 `SHARE_BASE_URL`。历史文件型分享也沿用该回跳并支持授权 |
| `WECHAT_OAUTH_FORCE_POPUP` | | 测试时设 `true`，每次打开分享显示授权引导，由用户点击后重新授权并请求微信弹出确认页；正式环境保持 `false` |
| `GATEWAY_CORS_ORIGINS` | | 允许的前端来源 |
| `REWRITE_ENABLED` 等 | | 洗稿开关与参数，详见 .env.example 注释 |
| `GATEWAY_USER_REPOSITORY` | 产品入口 | prism_ext.user_repository:MySQLUserRepository，产品账户不回退原生仓储 |
| `BUSINESS_DB_BACKEND` | 产品入口 | mysql；显式 SQLite 仅保留业务适配器隔离测试路径 |
| `DB_HOST / DB_PORT / DB_USER / DB_PASSWORD / DB_NAME` | MySQL 时 | 不使用连接串时配置；端口默认 3306，目标库名固定 fin_daily_agent |
| `BUSINESS_DB_URL` / `ARTICLE_DB_URL` | | 可选连接串（前者优先）；必须匹配所选适配器，密码特殊字符需编码 |
| `BUSINESS_DB_POOL_SIZE / BUSINESS_DB_MAX_OVERFLOW` | | 每进程连接池与临时连接数，默认 5 / 10 |
| `BUSINESS_DB_POOL_TIMEOUT / BUSINESS_DB_POOL_RECYCLE` | | 等待连接 / 回收连接秒数，默认 30 / 1800 |
| `BUSINESS_DB_CONNECT_TIMEOUT / BUSINESS_DB_READ_TIMEOUT / BUSINESS_DB_WRITE_TIMEOUT` | | 连接 / socket 读 / socket 写超时秒数，默认 10 / 30 / 30；不等于整个请求期限 |
| `BUSINESS_DB_SQLITE_BUSY_TIMEOUT` | | 显式 SQLite 模式锁等待秒数，默认 30；启用 WAL、外键检查和 FULL 持久化 |
| `OBS_ENABLED` | | `true` 时分享长图必须成功上传，失败报错且不预扣模板积分 |
| `OBS_ENDPOINT / OBS_AK / OBS_SK / OBS_BUCKET` | OBS 启用时 | 仅后端配置，不传给前端 |
| `OBS_PUBLIC_BASE_URL / OBS_SHARE_PREFIX` | | 图片公开地址及对象前缀；前缀默认 `financial-daily/share` |

## REST API

| 接口 | 说明 |
| --- | --- |
| `POST /api/share/generate` | 按所选文章 ID 生成并入库分享页 + 截图，记录当前分享人；支持模板及计费参数 |
| `GET  /api/share/list` | 当前分享人的分享记录、分享总数、资讯详情打开次数和首页微信独立访客数；同时返回本条/当日解锁状态 |
| `POST /api/share/{id}/unlock` | 分享统计积分解锁：`single` 为本条当日有效，`day` 为当日全部分享不限次；当天已有有效权益不重复扣费 |
| `GET  /api/share/{id}/stats` | 当前分享人的单条统计、关联文章及微信访客头像/昵称/逐人资讯详情打开次数；分享首页打开不计入点击 |
| `GET  /api/share/{id}/stats/visitors/{visitor_id}` | 当前分享人查看指定访客阅读过的文章及对应板块、逐篇打开次数和最近阅读时间 |
| `GET  /api/reports/today` | 今日日报卡片（已订阅按栏目过滤；未订阅返回三场公共分类日报） |
| `GET /api/reports/category-articles?ids=...` | 按分类日报 IDs 组装登录用户的日报咨询列表 |
| `GET /api/reports/push-view/{code}` | App 推送落地页内容；短码解析分类日报，不返回内部 IDs |
| `GET /pushadd/{code}` | 公开推送短链，仅 302 跳转到 H5，不返回正文 |
| `GET /api/reports/{kind}/content` | 兼容阅读口；按订阅/公共栏目读取分类日报 |
| `GET /api/conversations` | 展示历史会话列表 |
| `PUT /api/conversations/{session_id}` | 幂等保存轮次及对应 `thread_id` |
| `GET /api/conversations/{session_id}/turns` | `before` 游标补载；默认 10 轮，最多 30 轮 |
| `POST /api/reports/generate` | 手动生成某期（受服务器时间闸门约束，`force=true` 可跳过） |
| `GET/PUT/DELETE /api/reports/subscriptions` | 当前登录用户的栏目 × 场次订阅查询、原子保存、取消 |
| `GET /api/reports/subscriptions/options` | 订阅类别与场次选项 |
| `GET /api/reports/push-tasks`、`GET /api/reports/push-tasks/{id}` | 当前登录用户的订阅推送记录（不能读取他人任务；记录短码和分类日报 IDs，不含文章快照） |
| `POST /api/articles/ingest` | 洗稿入库 |
| `GET  /api/articles`、`GET /api/articles/{id}` | 文章库分页/详情 |
| `GET  /share/{id}`、`/share/{id}.png` | 公开分享页与截图（免登录）；条目显示来源标记与时间，标题进入站内资讯详情 |
| `GET  /share/{id}/article/{article_id}` | 当前分享关联的公开资讯详情；校验分享归属和删除状态，复用微信授权/非微信访问限制 |

业务 API 需项目登录：Cookie + CSRF 或本站会话 Bearer。平台 config/exchange、分享与推送短链等公开入口按实际路由白名单处理。公开页可选识别有效登录会话：
分享人本人访问首页或资讯详情不计点击、不显示微信授权或非微信限制；其他访客沿用现有访问规则。
分享首页与资讯详情分开计数，详情打开不会增加分享首页点击数。
分享统计权益保存到 `fin_share_unlock`：新分享默认锁定，支付后由分享列表恢复当日权限；
单次与当日权益均在次日失效，当天重复解锁已有权益不会再次扣费，次日可重新购买。

收费模板须明确确认后传 `premium_confirmed=true`；同一次生成重试复用 `request_id`，
新一次生成使用新 ID。余额不足或订单冲突等错误应展示后端返回信息，前端不自行扣模板积分。

## 对话交互约定（前后端契约）

SKILL（`skills/public/financial-daily/SKILL.md`）驱动对话流程，其中三个结构化输出块是
前端渲染契约，改格式必须前后端同步：

- ` ```template-options `：触发模板选择卡片（前端分批展示 8 款 + 自定义风格）
- ` ```share-confirm `：触发分享确认卡片，块内容留空
- ` ```suggest-options `：联想问题（纯字符串 JSON 数组，前端渲染为可点击 chips）

其他关键约定：生成/换分享页一律复用草稿（`use_saved_draft`），禁止重搜；
自定义配色必须传 `custom_theme`；场次相关请求一律走 `report_subscription` 工具。

## 开发

- 协作指南（含踩坑记录）见 [AGENTS.md](AGENTS.md)；框架层深度文档见
  [backend/AGENTS.md](backend/AGENTS.md)
- 后端改动 `prism_ext/` 后需重启服务；SKILL.md 改动即时生效（Agent 每轮重新读取）
- 工具函数可纯 Python 直调验证：`python -c "from prism_ext.daily_report import collect_and_classify; ..."`
  （StructuredTool 需走 `.func`）
- 日志：`backend/data/server-restart.log`；分享页产物：`backend/.deer-flow/share/`
- 新工作区依赖安装：在 `backend` 执行 `uv sync --locked`；不要通过修改 `sys.path` 接入。
  通用包单测见包内 README；业务回归仍运行 `dev-tests/test_mysql_business.py`、
  `dev-tests/test_interaction_revision.py` 和 `dev-tests/test_share_layouts.py`。
- 上游贡献范围与待验证项见 [存储适配器提案](docs/storage-adapters-proposal.md)。
- 中断模板订单恢复默认只预演，完成产物可补记成功，无结果订单默认人工核对。
  停止全部生成进程、备份账本后才执行恢复，见 [部署恢复步骤](deploy/DEPLOYMENT.md#64-中断模板订单恢复)。

## Docker 部署（测试环境，CentOS 7 + Docker 实测通过）

> 完整部署手册（离线镜像传输、监控自愈、升级回滚、故障排查）：[deploy/DEPLOYMENT.md](deploy/DEPLOYMENT.md)

两个镜像：后端（Python 3.12 + uv 锁定安装 + chromium 截图 + 中文字体，≈2.7GB）；
前端（Node 构建 dist + nginx 托管/反代，≈74MB）。本仓库与前端仓库 news-report-agent-web
需放在同一父目录（compose 中 web 服务的构建上下文是 `../news-report-agent-web`）。

```bash
# 1. 目录结构
#   <任意父目录>/agent        ← 本仓库
#   <任意父目录>/news-report-agent-web   ← 前端仓库

# 2. 配置
#    backend/.env 填 DeepSeek key / Prism token（见文件内注释）
cp compose.env.example .env    # 填 SHARE_BASE_URL=http://<测试机IP>:8080（必填，
                               # 分享链接前缀与登录跨站白名单都取自它）

# 3. 构建启动
docker compose up -d --build

# 4. 首启后取管理员初始密码，回填 .env 的 VITE_ADMIN_PASSWORD，再重建前端
cat backend/.deer-flow/admin_initial_credentials.txt
docker compose up -d --build web

# 5. 验证：浏览器打开 http://<测试机IP>:8080/，对话/日报/分享页全链路可用
```

运维要点：

- 升级：两个仓库 `git pull` 后 `docker compose up -d --build`
- 本次 UI/二维码更新需同时重建 `backend`、`web`；离线环境重新构建并导入两个镜像，
  详见 [本次升级步骤](deploy/DEPLOYMENT.md#611-本次-ui-与分享页升级2026-10-29)。
- 数据：财经业务数据在配置的 MySQL 中；`backend/.deer-flow`（框架存储/记忆/分享产物）与
  `backend/data`（遗留数据备份）继续挂载，业务库需按 MySQL 运维流程独立备份
- 重置管理员密码：
  `docker compose exec backend sh -c "cd backend && uv run --no-sync python -m app.gateway.auth.reset_admin"`
- 内网构建加速：`.env` 里配 `APT_MIRROR`（如 mirrors.aliyun.com）与 `UV_INDEX_URL`
- 日报调度默认关闭；显式开启后只在 07:40、11:40、17:40 的固定分钟尝试采集，失败不自动重试，重启不补跑。人工重试共用数据库预算及已完成的搜索缓存。多机共库通过 MySQL 命名锁保证同一场次只有一个执行者，调度 tick 也不会重复执行。

## 已知限制

- 对话与洗稿模型当前使用 deepseek-flash（config.yaml 中名为 deepseek-chat 的注册项，
  实际模型字段指向 deepseek-flash，与 backend/.env 的 DEEPSEEK_MODEL 保持一致）；
  v4 系均为推理模型，reasoning 与正文共享 max_tokens 配额，配置时必须给足
  （REWRITE_MAX_TOKENS≥16384），否则会出现 HTTP 200 但正文为空的情况；
  当前测试 Key 仅开放 deepseek-v4-pro / deepseek-flash 两个型号，
  请求其他模型名会被路由到轻量模型，新增模型注册时注意
- 调度器为后端进程内线程，只处理启动后到达时间的场次；多机部署依赖共享 MySQL 命名锁互斥


### 2026-11-04 对话分享与模板确认修复

- 已有日报的朋友圈文案、摘要压缩和标题润色属于财经资讯总结与分享，复用当前内容完成，不触发重新检索或分享图片生成。规则同步维护系统 product_rules、config.yaml 覆盖提示及 financial-daily 技能的源目录/运行目录。
- 对话收费模板由当前用户消息的 `template-consent` JSON 块授权，绑定 template、request_id、credits=5；create_share_report 的 ToolRuntime 读取真实最后一条 human 消息，模型参数或历史确认不能代替本次确认。REST 分享沿用已有 premium_confirmed 与界面确认流程；本次不改变价格和扣费幂等规则。
- 新增回归：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_template_consent.py dev-tests/test_interaction_revision.py dev-tests/test_share_layouts.py -q`。测试使用隔离存储，不扣实际余额。后端工具与系统提示修改需重启，本地共库调度保持关闭。

发布兼容性：本次积分确认协议需配套更新 news-report-agent-web 与本后端，建议先发布前端，再更新后端并重启。运行技能投影同步自 skills/public/financial-daily/SKILL.md；运维覆盖提示同步参考上述文案口径，环境文件不提交。旧前端尚未携带 template-consent 时，新后端会拒绝收费生成并要求重新确认。


### Jenkins test 分支发布

前后端独立发布脚本及国内镜像源配置见 [Jenkins 部署说明](deploy/jenkins/README.md)。将 web-test.sh 和 agent-test.sh 的完整内容分别放入两个 Jenkins 任务的 Execute shell；两任务均检出各自仓库的 test 分支。脚本独立构建和更新对应服务，复用服务器配置与持久数据，带发布锁、提交版本核对和失败回滚。

Jenkins 脚本进一步校验明确分支名及提交，master/test 同 SHA 也不能替代 test 选择；后端按依赖清单缓存第三方依赖，运行阶段直接继承依赖层，禁止重新引入整份 .venv 的跨阶段 COPY；并复用同提交/构建规则/基础镜像对应的整镜像。登录来源使用独立 GATEWAY_CORS_ORIGINS（纯 origin），不直接使用带路径的 SHARE_BASE_URL。详见 deploy/jenkins/README.md。


### 跨设备对话同步

同账号在手机、电脑打开同一会话时，共享任务进度与结果。同一会话一次只运行一个任务，
可以停止生成，或新建独立会话继续提问。断流尝试恢复原任务，恢复失败显示“恢复连接”，
不会自动重新提问。模型额度不足、重启和网络异常分别提示，已生成内容保留。

新版提交使用 `POST /api/threads/{thread_id}/chat-runs` 和固定请求编号，业务库的
`fin_chat_submission` 保存准入回执。积分以 hc 为唯一账本、无退还接口：预留只校验余额，
任务准入成功后经 CAS 收口才扣一次；发给 hc 的请求编号由业务编号稳定短化（超长编号会被 hc 拒绝）。
扣费失败不会静默记为已扣，而是标记待补扣，后续提问自动重试，补扣实现为 `chat_runs.retry_pending_debits()`；当前仓库没有独立 retry_pending_chat_debits.py CLI，离线调用需先核对原编号和流水。并发冲突未接纳的请求不扣费、无需退款。
超时结果未知先按原编号核对，不自动退款重放。普通模型在准入后失败不承诺自动退款，平台没有退款接口。
发布须先更新后端，再发布前端；旧端点保留兼容。日报定时调度保持关闭。


对话恢复进一步区分“后台已结束、结果待同步”和“任务仍在生成”；结果传输暂时失败可单独恢复，
不阻塞继续提问。并发登录恢复共用新会话，旧任务停止回执晚到不会切回旧对话。


### 2026-11-06 Chat report rendering regression

`/api/reports/today` returns an object containing `items`, not an array. The independent web client shares the validated subscription report-card API across home and conversation suggestions. `dev-tests/chat_sync_ui_smoke.py` now uses this production response shape and checks short operational answers plus closing/reopening chat; it performs no live searches or credit deductions. Deploy the web test branch to release this fix; no backend runtime or database changes are required.


### 2026-11-06 Clarification display contract

The native `ask_clarification` result can end a successful run without a final AI text. The independent web app must render its `artifact.human_input` question/context/options (legacy tool args as fallback), and show that it awaits the user. A normal next user message continues the request. Version-2 UI snapshots repair existing empty-answer placeholders by read-only state recovery, never by regeneration. `dev-tests/chat_sync_ui_smoke.py` covers restore and option-value submission with mock APIs only. This update requires only a web rebuild.

### 财经 MCP 搜索请求

搜索工具显式使用 `intent=finance` 与 `data_domain=finance`，由 Prism 统一执行采购优先和互联网补全。
日报摘要不再默认抓取全文，洗稿入库保留正文获取；早报采用覆盖跨日的时间档位，午晚报采用当天档位。
对话结果与日报 JSON 保留采购/互联网/未知来源标记，按真实响应追溯。请求样例、时间范围及来源边界见
[财经搜索接入约定](docs/PRISM_FINANCE_SEARCH.md)。本次没有增加自动重试，也不会重新开启日报调度。

对话、日报和分享内容现按条目标注“内部数据源 / 来源于互联网 / 来源未确认”。使用互联网资料时固定展示
免责声明，纯 MCP 内容不附来源于互联网说明；文章入库后仍保留来源。历史数据保留 unknown，
部署前先预演来源字段迁移，详见 [数据来源与免责声明](docs/DATA_SOURCES.md)。

分享页文章标题统一打开站内详情页，正文支持 Markdown 和常见 HTML 内容的安全转换，过滤脚本、iframe、危险链接和图片，
保留标题、列表、引用、表格和代码块等阅读结构。详情页面只读取当前分享关联文章，不直接打开外部来源。
