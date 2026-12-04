# 财经日报产品架构与数据归属

本文描述 2026-11-10 已发布的财经产品结构。框架内部组件详见 [deer-flow 架构](ARCHITECTURE.md)，启动方法见 [本地开发指南](LOCAL_DEVELOPMENT.md)。

## 服务与依赖方向

```mermaid
flowchart TD
    Portal[内部平台平台：手机号授权与积分] --> Web[news-report-agent-web：Vue H5]
    Web --> Proxy[Nginx：公网子路径与 SSE 代理]
    Proxy --> Product[prism_ext.server：产品装配入口]
    Product --> Gateway[app.gateway：鉴权与运行接口]
    Gateway --> Harness[deerflow：LangGraph 运行时]
    Gateway --> Accounts[可配置用户仓储]
    Accounts --> Users[(MySQL fin_daily_agent：fin_user)]
    Product --> Business[业务模型与 business_db]
    Business --> Storage[deerflow_storage：通用会话与方言]
    Storage --> MySQL[(MySQL fin_daily_agent：业务表)]
    Harness --> Runtime[(SQLite：线程、运行、检查点)]
    Harness --> Memory[文件记忆与 SQLite FTS5]
    Product --> External[Prism / 模型服务 / OBS / 微信 OAuth]
```

| 层 | 位置 | 负责什么 |
| --- | --- | --- |
| 产品界面 | `../news-report-agent-web/src/` | 展示、用户确认、SSE 观察、错误与恢复提示 |
| 产品扩展 | `backend/prism_ext/` | 平台登录、业务模型、计费回执、日报、分享、订阅与展示历史 |
| 通用 Gateway | `backend/app/gateway/` | JWT、会话、权限、运行准入及 HTTP/SSE 路由 |
| Harness | `backend/packages/harness/deerflow/` | 模型执行、检查点、工具、中间件和记忆 |
| 通用存储包 | `backend/packages/storage-adapters/deerflow_storage/` | 显式数据库配置、连接预算、会话/事务和方言 |

通用 Gateway 通过 `GATEWAY_USER_REPOSITORY=module:factory` 注入用户仓储；不硬编码导入业务包。Harness 不导入 `app`，通用存储包不导入 `prism_ext`、业务模型或业务环境变量。

## 账户与身份

`fin_user` 是产品账户的权威来源。手机号用于平台登录和资料展示，不作为本站账户合并键。

| 标识 | 来源 | 用途 |
| --- | --- | --- |
| `fin_user.id` | 本站 UUID；迁移时保留原框架 UUID | JWT 的 sub、业务所有权、线程和运行的用户关联 |
| `(platform, external_user_id)` | 平台授权返回；组合唯一 | 识别内部平台账户，推送时取得平台用户 ID |
| `username` | 本地账户；迁入管理员为 `admin` | 管理员密码登录和运维，不参与平台身份匹配 |
| `phone/nickname/avatar` | 平台资料快照 | 展示资料，更新不改变用户 UUID |

平台首次进入时按 `platform=hzy + external_user_id` 查找或创建账户；并发开户由唯一约束收口。已有禁用账户拒绝登录，归档 `platform=legacy` 所有者不开放登录。平台用户没有本站密码，不制造邮箱或第二套积分余额。

登录账户、JWT 校验、后台运行身份加载、管理操作和偏好读写共用 `MySQLUserRepository`。更改角色或禁用状态有独立写入口及最后管理员保护；不能拿旧用户快照覆盖新角色或禁用状态。

平台 accessToken/refreshToken 在 `fin_hzy_token` 中按内部 UUID 加密托管。浏览器收到的 Bearer 是本站会话 JWT，不是平台令牌。Fernet 密钥由本站 JWT 密钥派生，更换服务器必须保留密钥或让用户重新授权。

## 存储边界

| 权威来源 | 保存内容 | 边界 |
| --- | --- | --- |
| MySQL `fin_daily_agent` | 账户、平台资料、令牌密文、偏好、资讯、日报、计费流水、订单、订阅、分享和展示历史 | 不保存一套本地积分余额；配置或连接失败不回退 SQLite |
| 内部平台平台 | 用户授权及积分余额、实际扣减 | 本站流水仅供幂等与核对，不替代平台账本 |
| 原生 SQLite | AI 线程、运行、检查点、运行侧 PAT/登录限流等 | `config.yaml database.backend` 仍为框架支持的配置，不能填 mysql |
| 文件 + SQLite FTS5 | 用户长期记忆事实及派生检索索引 | FTS5 可重建，事实文件不是模型检查点 |
| 文件 / OBS | 分享 HTML、PNG、结果清单及上传对象 | 迁数据库不自动搬迁产物；公开 URL 与历史文件也要保持可达 |

原生 SQLite 中即使还存在 `users` 表，新版产品也不把它作为账户查询入口。上游默认用户仓储仍保留邮箱兼容，`User.email` 可空并不代表产品库还在存邮箱。

本次切换没有把旧展示历史、旧运行和检查点复制进 MySQL。测试服务器保留原运行目录及 JWT 密钥，这是保留既有挂载，不是新增了一次旧对话迁移。Redis 尚未接入；运行中的“同线程一个任务”约束仍由框架负责。

## 核心业务表

| 表组 | 表 | 权威关系 |
| --- | --- | --- |
| 账户 | `fin_user`、`fin_user_preference`、`fin_hzy_token` | 用户 UUID；平台组合身份唯一 |
| 资讯与日报 | `fin_article`、`fin_day_report`、`fin_day_category_report`、`fin_day_category_report_article` | 分类日报与文章关联是阅读内容来源 |
| 日报保护 | `fin_report_generation_budget`、`fin_report_config` | 日期+场次预算、检查点；表内运行配置即时生效 |
| 计费与准入 | `fin_credit_record`、`fin_template_order`、`fin_chat_submission` | 请求键、用户 UUID、状态和平台扣费事实 |
| 展示历史 | `fin_ui_conversation`、`fin_ui_conversation_turn` | 用户 UUID、会话 ID、唯一轮次键和向前游标 |
| 订阅推送 | `fin_subscription`、`fin_push_task` | `user_id` 一律为本站 UUID；平台 ID 发送时查用户表 |
| 分享访客 | `fin_share`、`fin_share_article`、`fin_share_unlock`、`fin_wechat_visitor`、`fin_share_click` | 分享人 UUID 与微信访客身份分离 |
| 迁移回执 | `fin_schema_migration` | 初始快照指纹，用于拒绝自动覆盖已变化的目标 |

`fin_hzy_identity` 已合并进用户表；`fin_credit_account` 和全局 `fin_report_subscription` 不再是当前事实源。推送任务保存分类日报 ID、标题、URL、短码和发送状态，不复制文章 JSON。

## 关键执行链路

**对话**：前端保持同一 request_id → `chat_runs.reserve` 校验和保存回执 → 框架准入并返回 run_id → CAS 收口后扣一次对话积分 → 后台继续执行 → 其他设备仅观察原运行。断流不另建请求，模型结果和 UI 展示历史独立保存。

**高级模板**：用户本次确认 → 请求键与指纹校验、余额预校验 → 复用已保存草稿 → HTML/截图/OBS → 成功路径扣分并记录事实。失败路径不预扣；旧状态名 `refunded` 不能作为平台已退款的证据。平台无退款接口，普通对话准入后失败也不能承诺自动退款。

**公共日报**：固定场次检索 → 轻量入 `fin_article` → 立即进入分类选稿 → 更新分类日报与 `classified` 状态。正常三场 5/4/4 次搜索；定向补抓另计。预算和搜索检查点持久化，重启不清零；多机公共调度与同场次生成使用 MySQL 命名锁。

**个人推送**：按栏目和场次保存订阅 → 消费分类日报组装任务 → 从 `fin_user` 取得平台 ID → 平台发送。公共采集、分类选稿、个人推送是不同阶段，个人订阅不代替公共采集开关。

**分享统计**：分享人创建分享 → 微信访客按授权身份记录访问 → 首页记录用于独立访客，资讯详情记录用于点击次数 → 所有者接口查看数据和购买当日权益。项目登录账户与微信 OAuth 访客不是同一张用户表。

## 并发与事务的实际范围

- MySQL 业务事务和原生运行库事务相互独立；业务回执连接两者，不是分布式事务。
- UI 保存分组锁、补扣进程锁等只覆盖单进程；不能据此宣称任意多实例部署已验证。
- MySQL 连接使用 READ COMMITTED。socket 超时不能证明写入未提交，先按原请求键核对。
- 迁移、备份和发布不调用搜索、模型、平台扣分；真实写并发测试仅使用明确指定的一次性测试库。
- 框架 skill mutations 尚含原生用户外键，产品启动会拒绝开启该可选能力；不创建 SQLite 影子用户绕过。
