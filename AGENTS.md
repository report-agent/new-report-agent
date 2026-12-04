# AGENTS.md

本仓库是**财经日报 AI 智能体**项目：以 deer-flow（字节跳动开源 LangGraph 智能体框架）为底座，
叠加 Prism 实时搜索、分享页生成、洗稿入库等自有扩展。框架代码已与业务代码合并为单一仓库。

> 框架原生深度文档（改动框架层前必读）：[backend/AGENTS.md](backend/AGENTS.md)、
> [frontend/AGENTS.md](frontend/AGENTS.md)。本文件只覆盖本项目（业务层）的协作约定。

## 阅读入口

[文档导航](docs/README.md) → [产品架构](docs/FINANCIAL_DAILY_ARCHITECTURE.md) → [本地开发](docs/LOCAL_DEVELOPMENT.md)。改业务前读 [prism_ext/AGENTS.md](backend/prism_ext/AGENTS.md)，改发布前读 [deploy/AGENTS.md](deploy/AGENTS.md)。框架、通用存储和业务的约束分别维护，不把框架可选能力当产品能力。

<a id="service-topology"></a>
## 服务拓扑

产品开发为 Gateway 8001 + 独立 news-report-agent-web Vite；测试服为 web Nginx 8080 的 `/daily-report/` → backend 8001。产品不使用本仓库的 Next.js frontend。2026-11-10 测试服已切 MySQL fin_daily_agent，代码基线和验收见 [发布记录](docs/RELEASE_20261110.md)；后续以容器 revision 为准。

<a id="repository-map"></a>
## 仓库与职责

- app/gateway：通用网关；packages/harness：框架；prism_ext：产品；storage-adapters：通用连接包。
- root config.yaml + backend/.env：后端配置；相邻 news-report-agent-web/.env.local：前端受控开发配置。
- docs：产品阅读与历史记录；deploy：当前运维、迁移、构建和回滚；dev-tests：业务隔离回归。
- 用户 UUID 是业务归属主键；平台 ID 是外部身份，手机号仅为资料。框架运行数据和展示历史分别存储。

<a id="commands-root-vs-module"></a>
## 命令工作目录

后端启动在 backend；pytest 的 PYTHONPATH=backend 示例在仓库根目录；前端命令在相邻 news-report-agent-web。Windows 用 PowerShell `$env:` 与 venv Scripts 路径，Linux 用环境前缀与 bin 路径；完整可执行例子见 [本地开发](docs/LOCAL_DEVELOPMENT.md)。测试进程覆盖仓储变量不等于修改产品部署配置。

## 我要改业务功能，去哪改？

2026-11-10 已完成 `fin_daily_agent` 无邮箱新库与运行代码适配；本次发布切换结果以服务器 release.txt 及容器 revision 为准。
`scripts/migrate_fin_daily_agent.py`（位于 backend）只允许写入该独立目标，默认预演，
以服务器真实框架用户 UUID 和平台绑定转换业务归属；旧对话/运行不迁，预算及计费事实保留。
`fin_user` 合并平台身份，令牌及业务表改用用户 UUID。`identity.py` 定义账户与令牌模型，
`user_repository.py` 提供无邮箱 MySQL 仓储；通用 Gateway 通过 `GATEWAY_USER_REPOSITORY=module:factory`
注入，不直接导入业务包。产品 server 默认选择本仓储，禁止回退原生 SQLite 账户。
本地 `.env` 已指向新库；测试服发布前暂停写入并做最终数据核对；实际切换结果以服务器发布记录及容器 revision 为准。
详情与当前切换待办见 [新库迁移记录](docs/FIN_DAILY_AGENT_MIGRATION.md)。

| 需求 | 位置 |
| --- | --- |
| 新增/修改 Agent 工具（搜索、分享页、入库） | `backend/prism_ext/tools.py`、`share.py`、`ingest.py` |
| 新增 REST 接口 / 调整服务组装 | `backend/prism_ext/server.py`（包装 `app.gateway.app`） |
| 日报场次状态 / 尝试预算 / 搜索检查点 | `backend/prism_ext/daily_report.py`（`fin_day_report`） |
| 业务存储适配 / 迁移 | `backend/prism_ext/business_db.py`、`database_providers.py`、`backend/scripts/migrate_fin_daily_agent.py` |
| 通用连接、会话与方言能力 | `backend/packages/storage-adapters/deerflow_storage/`（独立工作区包） |
| 展示历史 / 积分与模板订单 / OBS | `backend/prism_ext/conversations.py`、`credits.py`、`obs_storage.py` |
| 调整对话行为（检索纪律、确认/模板/联想问题交互） | `skills/public/financial-daily/SKILL.md` |
| 大模型 / 搜索 Key / 端口等配置 | `backend/.env` + 根目录 `config.yaml`（models 段） |

前端是独立仓库 `../news-report-agent-web`（Vue 3 + TS + Vite），对话页核心在
`src/components/ConversationPage.vue`，SSE 客户端在 `src/api/client.ts`。

## 关键约定（违反会出 bug，都是踩过的坑）

1. **生成/更换分享页禁止重新检索**：必须先 `save_report_draft` 落草稿，后续一律
   `{"use_saved_draft": true, "template": ...}`；自定义配色必须同时传 `custom_theme`
   （草稿复用时也要透传，否则退化为默认蓝）。
2. **SKILL.md 双目录同步**：改完 `skills/public/financial-daily/SKILL.md` 必须复制到
   `backend/.deer-flow/skills_view/public/financial-daily/SKILL.md`（运行时才读这份）。
3. **SKILL 中的结构化输出块是前后端契约**：` ```template-options `（触发模板卡片）、
   ` ```share-confirm `（触发"需要/不需要"确认卡片，内容留空）、
   ` ```suggest-options `（联想问题，必须是纯字符串 JSON 数组）。改字段要同步改前端解析
   （`ConversationPage.vue` 的 `wantsTemplatePick` / `needsShareConfirm` / `suggestFor` / `answerDisplay`）。
   确认卡片**不要**再靠正则匹配"需要我…分享？"的问句措辞触发（2026-10-27 踩坑：
   flash 模型换种措辞卡片就消失），share-confirm 块是唯一可靠信号，正则只是旧数据兜底。
4. **用户气泡 vs 模型指令分离**：前端 `send(text, display?)`，内部指令（复用草稿、
   禁止重搜等）只发给模型，气泡只显示用户友好文案。
5. **步骤序号只增不改**：deer-flow 会压缩上下文裁剪早期消息，步骤注册表按 tool_call
   key 持久化，禁止从消息列表整体重建（否则出现"第 9 次变第 6 次"的回退）。
6. **检索步骤只统计本轮**：values 快照含整个线程历史，必须按最后一条 human 消息切片
   （`currentTurnMessages`），否则换模板时会重演历史搜索进度。
7. **新建会话才会重置后端线程**：前端有两个 ⊕——主页顶栏的只是打开对话页
   （`store.conversationOpen = true`），对话页头部的才调 `newConversation()`
   （`resetThread()` + 清空本地轮次）。验证对话行为必须用后者，否则模型在同一线程里
   模仿自己之前的回复，改提示词看不出效果（2026-10-27 实测踩坑：连改 4 版规则无效，
   换线程立刻生效）。
8. **提示词禁止写负面示例/禁止枚举禁用能力**：写"❌ 不要说播客/PPT"模型反而会照着说。
   只写正面指令（"只讲这四项，没问的一律不提"），禁用项一个不列。
9. **答非所改先查用户长期记忆**：`backend/.deer-flow/users/<uid>/memory.json` 会被记忆
   中间件自动写入（含用户尝试过什么、环境限制等），模型每轮读取。出现"改了提示词但
   回复纹丝不动"时先检查 memory.json 与 `facts/` 目录有没有旧结论在作祟。
10. **能力口径以 config.yaml 工具注册 + prompt.py `<product_rules>` 为准**：当前对用户
    只开放四项能力（检索总结/三场日报/分享页/订阅）；`ingest_financial_news` 洗稿入库
    是内部流水线（定时日报/REST 用），已从对话工具注册中注释掉，不要恢复；
    环境无 bash/沙箱执行工具，播客、PPT、图表、Excel 分析等能力不开放、不宣传。
    `config.yaml` 的 `lead_prompt_overlay.append` 会在系统提示词最末尾再钉一次口径。
11. **内部平台用户体系（仅登录+身份，不含积分扣减）**：底层签名客户端统一用
    `app/gateway/hc_agent_client.py` 的 `call_open_api`（与积分扣减共用），本业务层在
    `backend/prism_ext/hzy.py`。登录开关 `HC_AGENT_LOGIN_ENABLED`（false=行为与未对接完全一致，
    本地管理员模式照旧；与扣减开关 `HC_AGENT_ENABLED` 相互独立）。回调地址 `/auth/hzy/callback`、
    换会话接口 `POST /api/v1/auth/hzy/exchange`；本地解析不了内网域名时把 `HC_AGENT_BASE_URL`
    改为 IP 并填 `HC_AGENT_HOST_HEADER=hc-agent.internal.example.com`（裸 IP 不带 Host 头全 404）。
    错误处理按平台 `msg` 分支不能只看 `code`（502/505/500 同码不同义）；accessToken/refreshToken
    Fernet 加密存 `fin_hzy_token`，严禁下发前端或写日志；平台身份合并到 `fin_user`，
    令牌和业务关联统一使用用户 UUID，不再生成合成邮箱。
    本地自测 mock 登录 `HCZY_MOCK=true`（授权码 `mock:昵称:手机号` 或任意值即换 mock 会话，
    仅限本机，测试服必须 false）；回归跑 `dev-tests/hzy_mock_check.py`。联调用
    `dev-tests/hzy_probe.py`（签名探测）与 `dev-tests/hzy_exchange.py`（真实授权码一键换令牌+用户信息）。

## 产品路线计划（2026-10-27 与业主对齐，按价值/成本排序）

以下保留原路线顺序；已完成项标明状态，其余为待办（状态更新于 2026-11-02）。

### P0 体验兜底

1. **停止生成按钮**：流式中断后端已支持，只差前端按钮（推理期长，用户需要反悔出口）
2. **SSE 断线自动重连**：断网/休眠后当前轮静默死掉，需断线检测 + "连接中断，点击重试"
3. **生成失败计费提示**：高级模板成功后扣费，截图/OBS 失败不预扣；普通对话准入后失败不承诺自动退款，平台无退还接口。产品提示应与实际计费边界一致
4. **定时日报失败告警**：场次生成失败时在首页透出"本场生成失败，点击重试"（上次晚报 failed 是翻库才发现）

### P1 产品功能（把"日报"做厚）

5. **历史日报归档页**：分类日报与场次状态已有记录，待加按日期翻看页
6. **分享页二维码（已完成）**：八款版式动态编码当前分享 URL，长图包含底部二维码
7. **分享页访问统计**：记录打开次数，卡片显示"已被查看 N 次"
8. **关键词订阅**：在三场日报之外订阅"半导体/LPR"等关键词，命中时首页红点（检索+入库管道现成）
9. **首页快讯分页/加载更多（已完成）**：资讯列表每页 10 条，上滑到底部附近加载下一页；加载失败保留已有文章并可重试

### P2 工程与运营（接真实用户体系前必做）

10. **对话历史列表（已完成）**：展示历史独立入库、会话回切、默认最近 10 轮及上拉补载
11. **每轮耗时与 token 成本埋点**：接计费前先要算清一轮对话的平均成本（flash 推理 token 不小）
12. **Prism 检索降级提示**：搜索服务不可达时快速失败并明确告知，不干等超时
13. **分享页过期与清理策略**：`backend/.deer-flow/share/` 只增不减，需定保留期

## 常用命令

```bash
# 后端（端口 8001，要求保持运行）
cd backend && .venv/Scripts/python.exe -m uvicorn prism_ext.server:app --host 127.0.0.1 --port 8001

# 后端改完 prism_ext 后需重启；SKILL.md 改动无需重启（Agent 每轮 read_file 读取）

# 前端类型检查（改 ConversationPage.vue 后必跑）
cd ../../news-report-agent-web && npx vue-tsc --noEmit

# 登录拿 cookie（REST 调试用）
curl -c cookies.txt -X POST http://127.0.0.1:8001/api/v1/auth/login/local \
  -d "username=admin&password=<当前环境获准的测试密码>"
```

## 测试与验证

- 分类日报由 `daily_report.collect_and_classify` 在检索入库 fin_article 后**立刻**选稿（2026-11-06 起），不再等公共日报抓取后 10 分钟；旧 `_run_category_report_at_fixed_time` 不再调用。进程重启后的去重依赖事务幂等，不得恢复每拍重建。
- 分类候选不足 3 篇时由 `category_report._supplement_candidates` 按分类和场次调用现有 `ingest_keyword` 定向补抓；达到 3 篇或搜索报错立即停止，不放宽文章发布时间窗口。主检索与补抓词分别来自 `fin_report_config.report_queries_*` 和 `category_queries_*`。
- `daily_report.start_scheduler` 记录启动时间，`_should_run_report_slot` 阻止公共日报补跑启动前已经错过的场次；手工生成入口不变，不得恢复启动自动补跑。
- 日报默认三场主检索总计 13 次搜索（5/4/4），实际次数按配置表数组计算；任何搜索错误即停止本期剩余关键词。
  每场每天默认最多 2 次生成尝试，手动/工具/定时共用数据库原子认领；重启不清零，force 不绕过预算。
  重试复用已完成关键词检索缓存，不因分类选稿失败重新搜索。关键词有序指纹变化时重建检索内容 checkpoint，但保留 attempts。
- 公共日报流程集中在 `backend/prism_ext/daily_report.py`：检索 → 轻量入 fin_article →
  category_report 选稿，并统一维护场次元数据与模型、预算、checkpoint、调度和订阅工具。
  不再有 DeepSeek 汇总、分享页/截图和 publish 步骤；用户推送仍由 subscription 依据分类日报数据独立完成。
- 2026-11-10 起彻底改造 `fin_day_report` 统一保存场次状态、生成预算与搜索 checkpoint，
  主键为 `report_date + kind + article_type`；状态为 pending/generating/generated/**classified**/failed。
  `daily_report.claim` 在同一次原子更新中完成次数认领、active=1 和 status=generating。
  不读写 `fin_report_generation_budget`，不做旧表历史迁移；
  旧 `fin_day_report` 结构须在启动前完成改造，`daily_report.py` 定义并注册当前 `FinDayReport` 模型。
  断点续跑语义：检索靠 checkpoint 只补剩余关键词；入库靠 URL 哈希/标题查重跳过；
  status=generated 重试直接从分类选稿续跑（`_classify_only`），不重复检索/入库；
  多机通过 `daily_report.exclusive_lock` 的 MySQL 命名锁互斥：同日期+场次只有一个
  执行者，调度 tick 也只有一个实例执行；锁由独立连接持有，进程崩溃/断连自动释放。
  持有命名锁后才允许 `_reclaim_stale_lock` 复位 generating/active=1 的遗留状态。
  REST `/api/reports/generate` 已指向 collect_and_classify；前端本期先不改。
- 2026-11-06 文章质量分：`fin_article` 新增 `quality_score`(SMALLINT 0-100) 与
  `quality_reason` 列，由 `business_db.initialize_schema` 对存量表幂等补列。
  评分在 `backend/prism_ext/quality.py`：无本地 embedding 模型，
  采用 DeepSeek 批量评分，只给未评分（NULL）候选补评；评分在
  `category_report.generate_category_reports` 选稿前触发，失败只记日志不阻断选稿
  （NULL 排在已评分文章之后），已评分的文章绝不重复送评。`_select_articles` 按质量分
  降序确定性选取前 5 篇，同分按发布时间、ID 降序，不再调用模型自由选文。
- 2026-11-06 日报抓取配置表 `fin_report_config`（键值，见 `backend/prism_ext/report_config.py`）：
  运行时开关和关键词放表里即时生效，由 `GET/PUT /api/reports/config` 管理（key 限定
  `report_config.DEFAULTS` 已知项，value 按 key 语义校验归一化）。质量配置为
  `quality_scoring_enabled`、`quality_score_batch`；三个 `report_queries_*` 配置主检索，
  四个 `category_queries_*` 配置分类补抓，均为 1–20 项的 JSON 字符串数组。
  模型已注册进 `business_db.register_models`，`value` 使用 LONG_TEXT；启动初始化自动建表
  并由 `seed_defaults` 实际补写缺失配置，已有值不覆盖；`remark` 保存配置中文名称。
  运行时只读表内实际值，不用代码默认值兜底。回归：`dev-tests/test_article_quality.py`（mock 网络）。
- 2026-11-02 本次搜索 HTTP 500 已确认由搜索服务代理额度耗尽引起。先在搜索/代理服务侧恢复
  额度与出网能力，保留调用预算；不要以反复重启、清空预算或循环搜索验证恢复。后续其他 500
  仍须依据服务日志判断原因，不能仅凭状态码认定代理额度耗尽。
- `PRISM_SEARCH_BASE_URL`、`PRISM_SEARCH_TOKEN` 必须显式配置；缺失不联网。搜索服务报错后
  默认冷却 600 秒，进程内熔断不代替持久日报预算；并发在途请求不能被撤回。
  中断后 active/generating 不自动抢占，先核对所有生成进程及产物；禁止盲目清空预算或无限重试。
- 搜索预算回归：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_search_budget.py -q`。
  独立 MySQL 回归使用显式一次性 `REPORT_BUDGET_TEST_MYSQL_URL`；测试仅操作随机命名的场次状态测试表。

- 业务层适配器不改变 deer-flow 运行和模型 checkpoint 存储：运行仍走框架的
  SQLite/PostgreSQL；产品登录账户已通过独立用户仓储改走 MySQL `fin_user`。不能配置 `config.yaml database.backend=mysql`。
- 新增适配器在通用包实现 `DatabaseProvider` 的 `url/engine/upsert`，在数据库实例构造前注册到
  对应 `ProviderRegistry`；注册表按实例隔离。通用包禁止导入 `prism_ext`、业务模型或读取业务环境变量。
  同时补齐方言类型、幂等写入和迁移支持，不能仅注册名称就宣称兼容。架构及切换步骤见
  [迁移手册](deploy/MYSQL_MIGRATION.md)。
- `engine(url, *, options=...)` 须消费已验证的 `EngineOptions`。socket 超时不代表事务未提交，
  禁止自动重放扣款/生成写事务；先按请求键核对状态。SQLite 每条连接启用外键、WAL 和 busy timeout。
- MySQL 适配器在整个 engine 上使用 READ COMMITTED，会覆盖服务端 REPEATABLE READ 等默认值。
  通用 Database 的初始化回调持有非重入锁，只使用传入的 Engine 建表/填充数据；回调内不能
  重入同一个 Database，或等待依赖该实例的工作，否则会死锁。正常会话操作须在初始化返回后开始。
- 多机共库调度使用 MySQL 命名锁互斥，所有生成入口必须经过 `exclusive_lock`，不得绕过；
  本地共用测试库仍设置 `DAILY_REPORT_SCHEDULER_ENABLED=false`，避免非预期抓取。
  测试使用隔离数据库，SQLite fixture 是有意覆盖兼容路径，
  不代表部署回退 SQLite，禁止清空真实账本或重置实际余额。
- 迁移出现业务数据分叉，先确认权威来源；只有明确授权后才使用 `--authoritative-business`，
  并通过 `--target-backup` 在服务器受限目录留存备份。迁移和备份在服务器完成。

- 财经业务存储统一由 `backend/prism_ext/business_db.py` 管理，
  `database_providers.py` 将原环境变量转换成通用包 `DatabaseConfig`；通用 `Database` 管理引擎、
  会话和事务，业务通过初始化回调保留建表/兼容迁移。当前部署明确配置 `BUSINESS_DB_BACKEND=mysql`，
  SQLite 仅通过显式选择保留兼容；MySQL 配置缺失或连接失败不能静默回退。
  `ingest._Base` / `_get_session` 保留为共享模型和会话的兼容导出，禁止新增本地 SQLite 回退。
  首次连接须注册全部模型；MySQL 使用 InnoDB/utf8mb4，较大的正文/日报/会话 JSON 使用 LONG_TEXT。
- Web 用户订阅以 `backend/prism_ext/subscription.py` 的 `fin_subscription` /
  `fin_push_task` 为准。新版两表 `user_id` 统一为 `fin_user.id` UUID，
  已移除冗余 `gateway_user_id/external_user_id` 列；发送时从 `fin_user` 读取平台用户 ID。日报文章列表的权威来源是
  `backend/prism_ext/category_report.py` 的 `fin_day_category_report` /
  `fin_day_category_report_article`；`fin_push_task` 只保存 `category_report_ids/title/url/short_code`
  与发送状态，不再存文章 JSON；真实库已移除旧 `payload` 字段。旧全局 `fin_report_subscription`
  不再作为 Web 订阅事实源。独立 api 项目历史订阅用
  `backend/scripts/migrate_api_subscriptions.py` 预演核对；分类日报/短码结构变更用
  `backend/scripts/migrate_push_category_schema.py`；订阅身份结构变更用
  `backend/scripts/migrate_subscription_identity.py`。以上迁移默认预演，`--apply` 才执行。
- MySQL 配置/DDL 回归：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_mysql_business.py -q`。
- 通用包回归：`backend/.venv/Scripts/python.exe -m pytest backend/packages/storage-adapters/tests -q`；
  使用锁定工作区依赖或独立 wheel 安装。真实 MySQL 测试只接受显式 `STORAGE_TEST_MYSQL_URL`
  的一次性测试库；禁止用业务库替代。包内 SQLite/SQL 编译测试通过不能代替真实 MySQL 验证。
- MySQL 迁移先停旧写入、备份、预演，再 `--apply`。已有资讯按 URL 哈希去重、新记录由 MySQL
  分配 ID；积分/历史等主键冲突须中止，不能覆盖账本。详情见 `deploy/MYSQL_MIGRATION.md`。

- UI 历史存储在 `prism_ext/conversations.py` 的 `fin_ui_conversation` / `fin_ui_conversation_turn`，
  与模型 checkpoint 分离；`conversation_id + id` 索引支撑向前游标分页，轮次键唯一约束实现幂等保存。
  保存使用有界会话分组锁，仍仅覆盖单进程；不代表多实例数据库级并发协调。
- 中断订单恢复在 `prism_ext/template_recovery.py` 与 `scripts/recover_template_orders.py`。
  默认预演；应用前停止全部共库生成进程并备份账本，核对请求指纹与 HTML/PNG/结果清单。
  缺少或有歧义的产物保留待核对；CLI 必须显式 `--user-id <本站UUID>`。
  补记成功可能触发平台扣费，先核对原流水与结果；历史 `--refund-missing` 名称不是平台退款接口，不新增退款流水冒充退分。
- 分享计费统一走 `build_share(..., bill_template=True)`（REST 与对话工具均开启）；定时日报内部生成
  沿用免费默认模板。免费键为 classic/magazine/minimal，其余五款及 custom 每次 5 积分，
  需 `premium_confirmed=true`，`request_id` 用于生成重试去重。成功扣费与事实流水由后端负责，前端只刷新余额。
- OBS 适配在 `prism_ext/obs_storage.py`，配置仅用后端环境变量；`OBS_ENABLED=true` 时上传失败
  必须使本次生成失败且不预扣模板积分，不能把未上传的本地图片标成成功。
- 交互业务回归：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_interaction_revision.py dev-tests/test_share_layouts.py -q`。

- 分享页新版版式在 `backend/prism_ext/share_templates/*.json`，动态填充、转义、二维码在
  `backend/prism_ext/share_layouts.py`；注册键仍以 `share.py` 的 `SHARE_TEMPLATES` 为准。
  JSON 分为 `page` / `item`，`@@字段@@` 单次替换，禁止把动态内容直接写入模板或复用静态二维码。
- 分享长图由 Playwright 驱动本机浏览器；超过 14,000 物理像素改用视口分段截图和 Pillow 拼接，
  避免 Chromium 高度限制裁掉后半段和二维码。二维码必须编码当前产物的完整 `share_url`。
- REST 用户分享保存到 `fin_share` / `fin_share_article`，文章标题、摘要、来源和 URL 均按
  `article_id` 从 `fin_article` 读取；旧对话工具和文件型分享保持兼容。日报正文接口先按 URL、
  精确标题关联已有文章，仅对仍有标题和原文 URL 的未入库条目补录 `fin_article`，不得强行关联其他文章。
  公开 DB 分享页仅为有效授权微信访客逐次写入 `fin_share_click`，匿名访问不落点击记录：分享首页访问的 `article_id=NULL`，资讯详情访问保存关联文章 ID；
  点击总数及逐人次数只统计资讯详情打开，首页记录只用于独立访客统计，并过滤历史匿名记录，避免首页打开及匿名点击干扰，旧记录自然兼容。现有 MySQL 表由初始化迁移补充
  `article_id` 及访客文章统计索引。微信授权身份保存到 `fin_wechat_visitor`（AppID + openid 唯一）。
  条目只展示发布时间，标题进入 `/share/{share_id}/article/{article_id}` 站内详情；详情必须校验文章
  属于当前分享且未删除。正文由安全 Markdown 渲染器处理，HTML 先转 Markdown，过滤脚本、iframe、危险链接和图片，
  支持标题、列表、引用、表格、代码块和安全链接，不跳转外部原文。
- 微信 OAuth 优先读取 `WECHAT_OAUTH_CALLBACK_URL`：含 `{share_id}` 时直接替换，否则作为站点前缀自动追加
  `share/{share_id}`；未配置时使用 `SHARE_BASE_URL` 回跳当前分享页。页面再调公开 `POST /share/wechat/callback`
  入库并种访客 Cookie，不经过项目登录；Cookie Path 必须取公网回跳地址的 `/share` 父路径，
  避免与内部 `SHARE_BASE_URL` 不一致造成重复授权；state 10 分钟、访客 Cookie 30 天且 HttpOnly。
  微信分享页和详情页不自动跳转 OAuth；需要授权时先展示底部渐隐引导并锁定首屏，向下滚动或点击
  资讯标题都只显示“授权后即可查看完整资讯”Toast，标题不进入详情；底部始终保持“为了获得更好的浏览体验 /
  请先进行授权”，不得被交互改写。由用户点击“去授权”主动进入完整授权，避免打开页面即自动进入
  `snsapi_userinfo`。授权成功回跳后恢复滚动和阅读。
  启用微信 OAuth 时，非微信环境在页面底部 20% 屏高保留透明度 0.5、背景模糊 14px 的原复制链接引导遮罩，只在原遮罩上方额外增加 64px 渐隐段，透明度和模糊从透明同步过渡至原遮罩，不把底部改成浅色实底；上方保留分享内容首屏，
  页面仍锁定滚动；资讯标题点击必须捕获拦截并显示“请在微信打开并授权后查看资讯详情”居中 Toast，1.8 秒后自动消失，不得进入详情或把该提示写入底部遮罩状态栏；
  复制链接使用原绿色按钮，支持时显示的系统分享按钮使用灰色，二者同行、同尺寸；复制失败提示手动复制地址栏；不得拼接非官方微信 Scheme。
  `is_snapshotuser=1` 是微信快照页虚拟账号，不入库也不种访客 Cookie；真实授权才保存资料。
  测试开关 `WECHAT_OAUTH_FORCE_POPUP=true` 会忽略已有 Cookie，每次打开显示授权引导，用户点击后
  重新授权并传 `forcePopup=true`；成功回跳用一次性 `authorized=1` 防止强制模式循环，页面加载后
  清除该参数；正式环境保持 false。
  AppSecret、code、access_token、refresh_token 仅在后端短暂使用，禁止入库或写日志。
  授权入口还需兼容 `backend/.deer-flow/share/{share_id}.json` 中的历史文件型分享；这类分享尚未有
  `fin_share` 行，但只要公开页仍可读取，就不能在微信授权入口报“分享不存在”。
  `/api/share/list`、`/api/share/{id}/stats` 与 `/api/share/{id}/stats/visitors/{visitor_id}` 必须校验当前分享人，
  公开页不得暴露访客资料。分享统计详情只展示长图和点击数据，以“查看分享原文”进入公开页；点击访客行进入
  独立阅读明细，标题前展示对应板块，并展示文章标题、逐篇打开次数和最近阅读时间。公开路由通过 FastAPI 可选登录依赖识别有效项目
  会话；分享人本人访问分享首页或文章详情不计数、不显示授权引导或非微信遮罩，查询参数不能声明本人身份。
  分享统计解锁统一走 `POST /api/share/{share_id}/unlock`，扣费成功后写入 `fin_share_unlock`：single 按用户、分享与当天日期
  对当前分享有效，day 按用户与当天日期对全部分享有效，两者次日均失效；当天已有有效权益不重复扣费，购买当日包不能被
  某条单次权益误判为已购买。single 的 scope_key 必须包含分享 ID 与日期，支持次日重新购买且兼容现有唯一约束。
  列表返回 unlocked/day_pass 供前端刷新恢复，新分享默认锁定且不自动写权益；权益表不是余额表，余额仍以 hc 为准。
  回归：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_share_persistence.py dev-tests/test_share_routes.py -q`。
- 新版模板回归：设置 `PYTHONPATH=backend` 后运行
  `backend/.venv/Scripts/python.exe -m pytest dev-tests/test_share_layouts.py -q`。
- 发布此 UI/二维码更新须重建前后端两个镜像，不能只重启容器；模板 JSON 与字体需随
  `backend/prism_ext/share_templates/` 一起进入镜像，部署流程见 `deploy/DEPLOYMENT.md` 6.1.1。

- `dev-tests/` 有开发期的 e2e 脚本与截图（接口冒烟、分享页生成、对话链路）
- 优先用纯 Python 直调工具函数验证（`save_report_draft_tool.func(...)`，StructuredTool
  需走 `.func`），再跑浏览器端到端
- 分享页产物在 `backend/.deer-flow/share/`（HTML + PNG，不入库）


### 2026-11-04 对话分享与模板确认修复

- 已有日报的朋友圈文案、摘要压缩和标题润色属于财经资讯总结与分享，复用当前内容完成，不触发重新检索或分享图片生成。规则同步维护系统 product_rules、config.yaml 覆盖提示及 financial-daily 技能的源目录/运行目录。
- 对话收费模板由当前用户消息的 `template-consent` JSON 块授权，绑定 template、request_id、credits=5；create_share_report 的 ToolRuntime 读取真实最后一条 human 消息，模型参数或历史确认不能代替本次确认。REST 分享沿用已有 premium_confirmed 与界面确认流程；本次不改变价格与扣费幂等规则。
- 新增回归：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_template_consent.py dev-tests/test_interaction_revision.py dev-tests/test_share_layouts.py -q`。测试使用隔离存储，不扣实际余额。后端工具与系统提示修改需重启，本地共库调度保持关闭。


### Jenkins 独立发布约定

- `deploy/jenkins/web-test.sh` 与 `agent-test.sh` 是可直接粘贴的独立 Jenkins Shell；不执行全量 `docker compose up --build`，每个任务只构建、切换自己的服务。修改脚本时同时更新 `deploy/jenkins/README.md`。
- 从 Git 提交归档源码到独立 release 目录；原 .env、config.yaml、数据目录和 Compose 配置由服务器维护，不做删除同步。构建、切换共用服务器发布锁；新镜像按 SHA 标记，失败恢复上一镜像。
- 国内 Python 源必须与 uv.lock 中 registry 一致，保持 `--locked`；uv 固定版本通过国内 PyPI 安装以避免 GHCR 隐式访问。web 构建参数来自服务器 BuildKit secret，不放入命令行或日志。
- Bash 外层和远程 heredoc 均需语法检查；变更回滚逻辑时验证构建失败不切换、启动失败恢复原镜像、只更新目标服务及配置不变。后端发布完成可以 reload nginx 解析上游，不能顺带重建 web。

Jenkins 脚本进一步校验明确分支名及提交，master/test 同 SHA 也不能替代 test 选择；后端按依赖清单缓存第三方依赖，运行阶段直接继承依赖层，禁止重新引入整份 .venv 的跨阶段 COPY；并复用同提交/构建规则/基础镜像对应的整镜像。登录来源使用独立 GATEWAY_CORS_ORIGINS（纯 origin），不直接使用带路径的 SHARE_BASE_URL。详见 deploy/jenkins/README.md。


### 跨设备会话与断流恢复（2026-11-05）

- `prism_ext/chat_runs.py` 提供后台提交及任务状态接口，复用框架的归属校验、幂等准入、只读接流和取消能力。
  `POST /api/threads/{thread_id}/chat-runs` 使用固定 request_id，绑定用户、线程、问题和展示文案的指纹；
  同编号不同内容拒绝。`GET /api/threads/{thread_id}/chat-runs/{run_id}` 返回归属校验后的状态及错误。
- 新增业务表 `fin_chat_submission` 必须在 business_db.register_models 注册。积分以 hc 为唯一账本且无退还接口：
  `reserve` 只做幂等预留与 `credits.check_balance` 预校验，不扣费；`create_run` 成功后 `admitted` 用
  CAS(reserved→admitted) 收口并调用 `credits.deduct('chat_turn', ref_id=key)` 只扣一次；
  明确准入拒绝只置 rejected（未扣故不退款、不写退款流水）。发给 hc 的 requestId/sessionId 由
  `hc_agent_client.hc_ref_id()` 从业务 ref_id 稳定派生为 ≤32 字符（hc 拒收 64 位 id 会返回
  code=500「积分扣减失败」且余额不动），本地 `fin_credit_record.ref_id` 仍保留原值用于对账。
  扣费失败不回滚回执（run 已存在），而是置 `debit_pending`；每次提交入口的
  `retry_pending_debits()` 按
  `fin_credit_record(ref_id=key)` 判重后补扣，补扣显式传 `user=row.user_id` 不依赖登录态。
  hc 整体不可用的免积分放行（ok=True/skipped=True）不算欠费。超时/500 结果未知保留编号核对框架
  幂等结果，不自动退款或换编号重放。它不是框架/业务两库间的分布式事务；reserved 记录不能盲目删除或清账。
- 后台任务 on_disconnect=continue；提交过程使用 await_drained，断连不遗弃记账。切换/新建会话只解除观察，
  明确点击停止才取消；同线程仍只允许一个任务。前端不能在空回复、断流或409时重发另一轮或独立重复扣分。
- 所有 `/api/.../runs/.../stream` 和 join 地址排除 gzip，代理关闭 SSE 缓冲；错误分别提示模型额度、鉴权、重启、超时和连接问题。
  UI 历史保持独立存储，已完成结果不能被旧设备的 thinking/streaming/error 覆盖，保留轮次幂等键和分页。
- 离线验证：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_chat_run_sync.py dev-tests/test_interaction_revision.py -q`。
  前端执行 `npm run test:chat-sync`、vue-tsc 和生产构建；浏览器模拟运行 `dev-tests/chat_sync_ui_smoke.py`，所有业务API mock。
  SQLite 回归不替代真实 MySQL 并发验证，真实回归只能用显式一次性测试库。本地和测试服日报调度保持关闭。


#### 2026-11-05 会话恢复边界补充

- 原请求积分已预留但准入回执未写入时，先从该线程的原生运行记录匹配 chat_request_id，补齐原 run_id；
  即使已有较新的任务运行，也不能把已完成的原请求误判为新冲突或再次准入。
- 浏览器任务终态与结果传输分离：快照暂时失败显示“结果待同步”，已结束任务不保持生成锁；恢复仅观察，不重新提交。
- 并发旧会话401返回时先比较请求携带的CSRF版本；已有登录刷新则复用，不重置新令牌。所有异步停止/冲突恢复回调跨视图await后再次校验视图版本。


### 积分流水 balance_after（2026-11-06 初修 / 11-09 补修）

- 初修（11-06）：`prism_ext/credits.py` 的 `deduct()` / `complete_template()` 曾以 `isinstance(remaining, int)` 判断 hc 的 `remainingPoints`，而该字段实测是数字字符串（如 `"5994"`，见 `hc_agent_client.py:450` 注释），统一由 `_parse_balance()` 做 `int()` 转换。
- 真因（11-09 发现当天新记录仍为 0）：`/api/points/deduct` 返回的 `data` **不带** `remainingPoints`；余额只在 `/api/oauth2/userinfo/by-token`。`hc_agent_client.py:18` 文件头本就注明 `get_remaining_points(...)` 用于「回填本地操作记录的剩余余额」，实现却从扣减返回里取，字段缺失 → `_parse_balance(None)` → 0。项目里所有已验证的 `remainingPoints` 读取都来自 userinfo（`hzy.py:360`、`dev-tests/hzy_exchange.py:82`、`scripts/test_hc_deduct.py:138`）。
- 修复（11-09）：两处扣减路径取 `raw = hc_data.get("remainingPoints")`；`raw is None` 时回查 `get_remaining_points(user)`（该函数已兼容字符串与异常），仍失败才记 0。表结构、前端契约均不变。
- 排查线索：`POST /api/credits/deduct` 响应的 `data.hc` 就是 hc 扣减返回的原始 `data`（`server.py:899` 原样透出），抓一次响应即可确认字段是否存在。
- 回归：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_credit_balance_after.py -q`。


#### 2026-11-06 实时对话过程回归

- 框架上下文中间件会把请求拆成 system(id=request_id) 和 human(id=request_id__user,name=user-input)。
  前端本轮匹配必须同时兼容原始human ID及__user后缀，不能因此丢掉搜索工具、检索结果和正文快照；__memory/隐藏引用不是新用户轮次。
- 浏览器模拟必须使用这个原生结构，断言搜索词、步骤及具体命中结果可见，并验证旧done历史只读补齐。不能只模拟plain human ID或空messages。
- SSE观察不可用时最多一次重接，随后只读轮询同一任务状态/checkpoint继续展示过程；永久401/403/404或授权失效停止自动重连。
  任何降级/补历史都不得再次生成或扣分；步骤仍按tool_call_id保持稳定序号。


### 2026-11-06 Chat report rendering regression

`/api/reports/today` returns an object containing `items`, not an array. The independent web client shares the validated subscription report-card API across home and conversation suggestions. `dev-tests/chat_sync_ui_smoke.py` now uses this production response shape and checks short operational answers plus closing/reopening chat; it performs no live searches or credit deductions. Deploy the web test branch to release this fix; no backend runtime or database changes are required.

### 2026-11-06 日报采集止损

- 日报调度默认关闭，仅显式 true/1/yes 才启动；本地及测试服保持 false。固定场次只在获取分钟触发，failed 不自动重试，不补跑错过场次。600 秒是人工重试的最小间隔，不是自动调度周期。
- 人工重试仍共用 `fin_day_report` 的总次数、在途标志与搜索 checkpoint；不得删除预算、清空 failed 或通过重启绕过限制。默认 13 次是公共日报三场主检索基线，实际按配置计算，不含用户主动搜索及分类日报候选不足时的定向补抓。
- 旧迁移/恢复脚本不得开启调度；测试服仅通过 test 分支部署。禁止保留指向旧发布目录并能启动服务的健康检查 cron。2026-11-06 已备份并停用该过期任务，未停止当前服务、修改业务数据或发起搜索。
- 回归：`dev-tests/test_search_budget.py` 与 `backend/tests/test_financial_subscription.py`，均使用隔离存储和模拟搜索。


### 2026-11-06 Clarification display contract

The native `ask_clarification` result can end a successful run without a final AI text. The independent web app must render its `artifact.human_input` question/context/options (legacy tool args as fallback), and show that it awaits the user. A normal next user message continues the request. Version-2 UI snapshots repair existing empty-answer placeholders by read-only state recovery, never by regeneration. `dev-tests/chat_sync_ui_smoke.py` covers restore and option-value submission with mock APIs only. This update requires only a web rebuild.

### 财经 MCP 请求契约

- `prism_ext/tools.py` 的调用端使用 `intent=finance/data_domain=finance`；供应商 token 只由 Prism 管理。
  `web_search` 默认 `need_content=false`，支持显式 `time_range`；固定日报只取摘要，`ingest_keyword` 显式取正文。
- 固定早报跨日，用 OneWeek 后按场次过滤；午晚报用 OneDay。财经 OneDay 是北京时间当天。
  Count 为 10–50；采购不足的补全由搜索服务负责，日报端不再额外请求一次网页降级。
- `SourceType` 规范化为 `source_type=mcp/web/unknown`；缺失标记保留 unknown。日报来源按实际检索 URL 回填，
  不能相信模型伪造的采购标记，也不能用 AuthInfoLevel 代替来源。`fin_article.source_type` 持久化新文章来源，历史默认 unknown。
- 回归：`dev-tests/test_prism_finance_contract.py`、`dev-tests/test_search_budget.py`、
  `backend/tests/test_financial_subscription.py`；全部模拟网络和隔离存储。修改技能须同步源与运行目录。
  详见 [接入约定](docs/PRISM_FINANCE_SEARCH.md)。调度仍默认关闭，预算及账本不得重置。

### 用户可见来源说明

- `prism_ext/provenance.py` 统一三类标记及免责声明。web 固定显示互联网资料说明；纯 mcp 不显示该说明；未知来源保留 unknown。
- 对话草稿由真实 web_search ToolMessage 校准来源，REST 分享从 fin_article 解析来源。禁止直接信任模型或客户端声明的 mcp。
- 来源字段迁移 `backend/scripts/migrate_article_provenance.py` 默认预演，`--apply` 才增加字段；不推断旧记录来源。
  八款模板和自定义模板、HTML/PNG、日报及详情都需覆盖；前端版本 3 快照只读补齐历史来源，不重新检索。
- 部署及回归见 [来源规则](docs/DATA_SOURCES.md)。同库调度继续关闭，不能清预算、补搜索或重置账本来验证显示效果。

### 2026-11-10 无邮箱用户仓储

- 产品 `prism_ext.server` 使用 MySQL `fin_daily_agent` 账户仓储，注册、JWT 校验、管理、用户偏好与后台运行身份加载共用该入口；MySQL 故障或连到邮箱旧结构时失败，不回退原生账户。
- `fin_user.id` 是内部归属主键；内部平台 ID 在 `(platform, external_user_id)` 唯一绑定，不以手机号合并账户。归档 legacy 所有者保持禁用，不开放登录。
- 原生用户模型仍保留可空 email 供上游默认仓储兼容；产品表和业务查询无邮箱依赖，平台授权响应只返回 UUID、用户名、昵称及平台 ID。本地管理员用户名默认 admin。
- `fin_hzy_identity`、全局 `fin_report_subscription`、本地余额表不再由产品初始化创建；旧结构迁移脚本禁止操作新库，使用 `migrate_fin_daily_agent.py`。
- 恢复模板订单 CLI 需显式 `--user-id <UUID>`，不再使用无登录态的邮箱兜底。框架技能变更（skill mutations）含原生用户外键，产品尚不支持开启该可选能力；不创建影子用户规避外键。
- 回归：`PYTHONPATH=backend backend/.venv/Scripts/python.exe -m pytest dev-tests/test_fin_daily_agent_runtime.py dev-tests/test_fin_daily_agent_migration.py dev-tests/test_template_consent.py dev-tests/test_share_layouts.py -q`。全部使用隔离存储及 mock 平台接口。真实新库仅做只读兼容检查，不用作并发测试库。

### 文档与发布状态维护

- 当前产品结构以 docs/FINANCIAL_DAILY_ARCHITECTURE.md 为入口，框架架构文档保留通用规范并标明适用范围。
- 迁移快照、测试结果和发布记录写明日期；2026-11-10 发布已完成，不再将 fin_daily_agent 描述为待启用。文档更新后未重新构建应用时，容器仍显示原已发布代码 SHA，这是预期的文档/运行版本区分。
- 旧迁移手册归档为 deploy/MYSQL_MIGRATION_20261102.md；当前入口是 deploy/MYSQL_MIGRATION.md。不要执行旧表结构下的覆盖或退款示例。
- 当前未提供独立 retry_pending_chat_debits.py CLI；已存在实现为 chat_runs.retry_pending_debits()。新增工具后再更新命令，不把历史计划当成已实现能力。
- 修改文档核对本地链接、文件名、工作目录、命令参数和表字段；纯文档不运行真实生成、计费或服务重建。
