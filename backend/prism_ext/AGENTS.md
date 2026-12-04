# 财经业务扩展协作约定

本目录在 deer-flow Gateway 上装配财经日报产品。先读 [根约定](../../AGENTS.md) 和 [后端框架约定](../AGENTS.md)；当前业务结构见 [产品架构](../../docs/FINANCIAL_DAILY_ARCHITECTURE.md)。

## 文件与职责

| 文件 | 修改范围 |
| --- | --- |
| `server.py` | 产品启动验证、路由装配、分享公开页及 REST 入口 |
| `identity.py` / `user_repository.py` / `hzy.py` | 无邮箱账户模型、框架用户仓储实现、平台授权与令牌托管 |
| `business_db.py` / `database_providers.py` | 完整模型注册、产品 schema 初始化、业务配置桥接 |
| `credits.py` / `chat_runs.py` | 平台计费事实、模板订单、准入回执和待补扣 |
| `conversations.py` | 展示历史、所有权、轮次幂等及游标分页 |
| `daily_report.py` | 公共采集、分类选稿、场次状态、检查点、原子预算、命名锁、调度及订阅工具 |
| `category_report.py` / `quality.py` / `report_config.py` | 分类日报、质量排序和表内运行配置 |
| `subscription.py` | 个人订阅、短码、分类日报关联和平台推送 |
| `share.py` / `share_layouts.py` / `wechat_share.py` | 分享持久化、模板、二维码、公开阅读与访客统计 |
| `obs_storage.py` / `template_recovery.py` | 对象存储上传、订单产物核对 |
| `tools.py` / `ingest.py` | Prism 搜索、内部洗稿和入库 |

公共生成、断点续跑、场次预算和调度统一在 `daily_report.py` 维护，不再拆分为独立流水线或预算模块。

## 身份与所有权

1. 产品账户以 MySQL `fin_user.id` UUID 为归属主键；平台 `(platform, external_user_id)` 只用于绑定和平台调用。手机号、昵称、邮箱都不是业务所有权键。
2. 本目录不新增 `user_email`、`owner_email`、`fin_hzy_identity`、本地余额表或冗余订阅身份列。旧结构转换只能在明确的迁移脚本中出现。
3. 请求用户从已认证的请求或 runtime user context 读取；无会话就拒绝，不默认归到管理员。`_request_owner` 返回单个 UUID 字符串，调用方不能继续按邮箱元组解包。
4. 新账户模型必须在 business_db 完整注册，字段与 [新库 DDL](../../deploy/sql/fin_daily_agent.sql) 一致。跨库用户外键、SQLite 影子账户和连接失败后的本地回退都不可替代仓储适配。
5. 平台令牌保持后端加密，不写响应、日志或前端；本站 JWT 和平台令牌要在文档及代码中明确区分。

## 存储、异步与事务

- 通用连接、方言和 upsert 能力归 `deerflow_storage`；通用包不依赖本目录。产品初始化回调只使用传入 Engine，不重入同一个 Database。
- 同步 MySQL I/O 在异步路径中放到 worker；持久写入在取消时等待完成。发生 socket 超时先核对原请求状态，不自动重放事务。
- 业务库和原生运行库是两套事务，不把回执称为跨库原子事务。进程锁和 MySQL 命名锁的范围须分别说明。
- 用户仓储角色/禁用更新走独立入口，保留最后管理员保护；密码更新不恢复旧角色或禁用状态。

## 积分与生成

- 平台是余额与扣费事实的权威源；本地只记流水、订单、权益和准入回执。
- 对话 reserve 不扣费；准入成功后 CAS 收口并扣一次。reserved / debit_pending 要按原编号核对，不删除后换编号重放。
- 高级模板成功后扣费，截图/上传失败不预扣。平台没有退款接口；旧 refunded 状态与 `--refund-missing` 名称不能表述为已向平台退回积分。
- 平台不可用的现有 free_mode 路径不等于数据库可回退，也不等于余额为零；修改计费策略需单独说明。
- 换模板先复用草稿，不重新检索；收费模板本次确认需满足根 AGENTS 中的前后端契约。

## 回归与排障

账户、UUID 关联、分享路由或计费更改优先运行 [本地开发指南的业务回归](../../docs/LOCAL_DEVELOPMENT.md#选择验证范围)。新增所有权路径同时验证当前用户、其他用户、未登录及不存在资源；业务修改后重启本地后端再验证实际 HTTP。

测试使用隔离库和 mock 网络；共享库只做获准只读检查。不要因为旧测试期待 CreditAccount 或身份冗余字段，就恢复已经移除的产品表。不可用的历史运维脚本应明确标记，不在文档中杜撰命令。

纯文档更新核对路径、链接及实现事实即可，不发起真实搜索或扣费。修改产品规则/技能时继续遵守根约定的双目录同步。
