# fin_daily_agent 新库初始化与迁移

日期：2026-11-10。目标库名固定为 `fin_daily_agent`，不同环境使用不同服务器地址，不再通过 dev/test 库名区分。

## 当前交付状态

已在现有测试服务器的 MySQL 上创建并填充新结构，共 22 张表。用户与财经业务数据已迁入；不迁入旧对话展示历史、框架线程、运行及检查点。

**测试服务已于 2026-11-10 完成构建和切换，当前使用 fin_daily_agent。** 后端 df0637a、前端 2a80ceb；后续实际状态以服务器发布记录和容器 revision 为准。运行代码已完成邮箱移除、MySQL 用户仓储和 UUID 关联适配；新代码与旧邮箱库不兼容，需要前后端配套发布。迁移脚本不修改配置、重启服务或启用调度。

源码入口：`backend/scripts/migrate_fin_daily_agent.py`。新库实际 DDL 导出：`deploy/sql/fin_daily_agent.sql`，仅结构，不含数据、密码哈希或平台令牌。

## 环境配置与当前实际结构

2026-11-10 已准备以下配置文件：

| 文件 | 用途 | 数据库 |
| --- | --- | --- |
| 本地 `backend/.env` | 当前本地配置；独立运行库启动自测已通过 | `fin_daily_agent` |
| 本地 `backend/.env.fin_daily_agent` | 基于当时完整配置生成的历史准备文件，包含私有配置，已加入 Git 忽略 | `fin_daily_agent` |
| `backend/.env.example` | 新版配置模板，含用户仓储入口 | `fin_daily_agent` |
| `compose.env.example` | 提示数据库参数由后端 env 提供 | 不重复声明数据库配置 |
| 测试服 `/opt/web/fin-daily/backend/.env` | 当前服务生效配置，已完成切换 | `fin_daily_agent` |
| 测试服 `/opt/web/fin-daily/backend/.env.fin_daily_agent` | 同服务器复制的完整历史准备文件，权限 0600 | `fin_daily_agent` |

新配置文件均为 `BUSINESS_DB_BACKEND=mysql`、`DB_NAME=fin_daily_agent`、`DAILY_REPORT_SCHEDULER_ENABLED=false`，并配置 `GATEWAY_USER_REPOSITORY=prism_ext.user_repository:MySQLUserRepository`。存在 `BUSINESS_DB_URL` 或 `ARTICLE_DB_URL` 时也同步替换 URL 中的数据库名，避免高优先级连接串覆盖 DB_NAME；地址与密钥沿用各自环境，不把本地密钥覆盖到服务器。

部署包旧副本 `deploy/bundle/backend/.env` 未配置业务数据库参数，未向该旧包复制凭据。本地 `.env` 旧内容在忽略的 `backend/data/fin-daily-env-before-*.env` 备份。服务器 Compose 仍读取原 `backend/.env`，不会自动读取历史准备文件。本次最终核对和受控发布已完成；切换时只变更现有服务器配置中必需的数据库/仓储字段，保留其余最新值。历史准备文件不作为未来配置权威副本。

当前已发布结构：

```mermaid
flowchart TD
    Platform[平台手机号授权 / 积分权威源] --> App[Gateway + prism_ext]
    H5[Vue H5] --> App
    App --> Accounts[可插拔用户仓储：fin_user]
    Accounts --> New[(MySQL fin_daily_agent)]
    App --> Business[资讯、日报、计费回执、分享、订阅、展示历史]
    Business --> New
    App --> Runtime[(SQLite：AI 线程、运行、检查点)]
    App --> Memory[文件记忆 + SQLite FTS5 索引]
```

Redis 尚未接入。源码已将 `fin_user` 作为产品鉴权权威入口；原生 SQLite `users` 表即使存在，也不承担新版产品账户查询。默认的通用 Gateway 仍保留上游邮箱仓储兼容；产品入口自动选用 MySQL 仓储并验证库名，错误配置会失败，不能静默回退。

## 新用户结构

- `fin_user.id` 保留服务端原生账户 UUID，供业务归属及框架执行关联。
- `platform + external_user_id` 唯一，平台用户 ID 以原授权账户及平台身份绑定为依据，不从手机号或合成邮箱猜测。
- 普通平台用户没有本站密码；原本地管理员保留密码哈希与令牌版本，新结构通过独立 `username` 表达管理登录名。
- 平台昵称、头像、手机号按需要缓存；不保存邮箱，不保存一套本地积分余额。
- 原 `fin_hzy_identity` 合并进 `fin_user`，不另保留重复身份表。
- `fin_hzy_token` 改用 `user_id` 主键和外键关联 `fin_user`，密文原样保留。
- 用户配置放 `fin_user_preference`，按 `user_id + key` 保存。
- 业务 `user_email` / `owner_email` 字段移除；订阅、推送不再重复保存平台 ID 与框架 ID，通过用户表关联解析。

旧业务库的 `users` 是独立 API 项目的账户，整数 ID 与 deer-flow UUID 不同，未作为本站用户来源迁入。用户数据以测试服务器正在使用的框架库及平台绑定为源，本地开发 SQLite 没有覆盖服务器账户。

## 本次迁移快照

| 表 | 行数 | 说明 |
| --- | ---: | --- |
| fin_user | 11 | 8 个平台账户、1 个本地管理员、2 个禁用归档账户 |
| fin_user_preference | 0 | 源框架无已保存偏好 |
| fin_hzy_token | 5 | 原样保留加密平台令牌 |
| fin_article | 21,116 | 保留现有资讯及有效内容字段，文章 ID 不变 |
| fin_credit_record | 177 | 扣费事实留痕，不重复扣减 |
| fin_template_order | 32 | 其中 15 条 pending 原样保留，不自动结算或恢复生成 |
| fin_day_report | 41 | 公共日报状态记录 |
| fin_day_category_report | 76 | 分类日报 |
| fin_day_category_report_article | 382 | 分类日报文章关系 |
| fin_report_generation_budget | 24 | 初始迁移时的历史快照；后续场次改造已移除该表，不再保留其预算与缓存 |
| fin_report_config | 2 | 保留实际配置值 |
| fin_subscription | 6 | 用户归属转换为 UUID |
| fin_push_task | 24 | 分类日报关联与发送状态保留 |
| fin_share | 75 | 原分享 ID、用户归属及 URL 保留 |
| fin_share_article | 570 | 文章 ID 与分享关联保留 |
| fin_wechat_visitor | 9 | 微信访客身份 |
| fin_share_click | 295 | 原访问记录 |
| fin_share_unlock | 12 | 原解锁权益与有效日期 |
| fin_chat_submission | 0 | 仅建新表，不迁旧运行提交记录 |
| fin_ui_conversation | 0 | 仅建新表，不迁旧对话 |
| fin_ui_conversation_turn | 0 | 仅建新表，不迁旧轮次 |
| fin_schema_migration | 1 | 初始化回执及逐表校验结果 |

2 个归档账户对应旧业务记录中已无法在当前框架账户表找到的 UUID。保留原记录归属，`platform=legacy/status=disabled`，没有密码、没有平台绑定；不把旧业务数据转移给恰好复用了同一邮箱的新账户。

源库中的 API 用户、标签、采集日志、各类备份表、已停用的 `fin_credit_account`、旧全局 `fin_report_subscription` 不进入本项目新库。当前仍有内容和用途的资讯字段保留，未按名称猜测后丢弃正文等数据。

## 首次迁移执行与校验（历史执行过程）

首次准备时脚本在原后端容器内使用旧源库配置执行。当前运行 env 已是目标库，不能直接按下列历史命令重跑；源环境的选择和适用条件见 [当前迁移手册](../deploy/MYSQL_MIGRATION.md)。数据与受限备份留在服务器。

```bash
cd /app/backend

# 默认只读预演
.venv/bin/python scripts/migrate_fin_daily_agent.py \
  --framework-db /app/backend/.deer-flow/data/deerflow.db

# 预演通过后应用，只允许目标 fin_daily_agent
.venv/bin/python scripts/migrate_fin_daily_agent.py \
  --framework-db /app/backend/.deer-flow/data/deerflow.db \
  --backup-dir /app/backend/.deer-flow/migrations/fin_daily_agent \
  --apply
```

保护与结果：

1. 源 MySQL 使用只读一致性快照；框架 SQLite 使用 `mode=ro`。
2. 不允许源、目标同名，不覆盖非空目标库，不删除源表与源字段。
3. 活动运行、活动日报预算、生成中的日报和未收口的对话准入/补扣回执会阻止迁移。历史 pending 模板订单可以原状态迁入，不发起业务动作。
4. 检查身份重复、冲突 UUID、唯一键，以及用户/分享/文章/分类日报/推送关联。
5. 在服务器私有目录创建备份：目录 0700、文件 0600。备份包含敏感账户资料，仅供受限恢复；不下载到工作区。
6. 新库数据在一个事务中写入，逐表比较行数及全部字段内容指纹，提交后通过新事务再次验证。
7. 初次准备时遇到 MySQL DDL 错误以及时间精度校验不一致；空表阶段核对后继续初始化。新用户时间列采用 DATETIME(6)，避免损失框架时间戳微秒。失败的数据写事务未成为已提交的导入结果。
8. 已写迁移回执。复查返回 `already_applied`，会验证原快照而不重新插入；目标内容已变化时拒绝自动覆盖。
9. 实库核对 `email` 列为 **0**，跨库外键为 **0**，旧对话和运行提交的三个业务表均为 **0** 行。

本次成功应用的服务器备份：

`/app/backend/.deer-flow/migrations/fin_daily_agent/20261110T062125587698Z-source.json.gz`

平台令牌密文依赖原加密密钥。迁移到另一服务器时须通过安全配置保留密钥或要求用户重新授权；不能仅复制密文后宣称令牌必然可用。

## 代码适配完成项

- 无邮箱 MySQL 用户仓储，覆盖平台开户、用户名密码登录、JWT/Bearer 共用身份加载、管理角色、禁用状态、最后管理员保护和偏好存储。
- 内部平台令牌按 UUID 托管，身份信息直接更新 fin_user；平台账户不因手机号相同自动合并。
- 计费、对话提交/展示历史、分享及订阅均使用内部 UUID；推送发送时读取平台 ID，不重复保存身份字段。
- 不再创建旧身份表、全局订阅表和本地余额表；旧迁移脚本拒绝新库。模板订单恢复脚本显式要求用户 UUID。
- 前端管理员配置改为 VITE_ADMIN_USERNAME=admin，并同步 Docker/Compose 模板；平台授权入口保持原流程。
- 框架运行、检查点、PAT/限流等运行侧记录仍使用原生库；技能变更可选功能含原生 users 外键，暂不支持在产品开启，不通过影子用户绕过。

## 已完成的服务器切换

2026-11-10 配套构建两个镜像，暂停测试入口并确认 active_runs=0，停止旧后端写入后再次比较最新源投影、迁移回执及目标准备数据，均无差异，因此本次没有覆盖目标或补迁新流水。

已在受限 release 目录备份原 env/config、旧源业务、新库准备快照和原生 SQLite 一致性副本；更新必要环境字段、启动新版后端和前端后，核对 revision、静态 JS 与代理登录/API，5 组迁入平台令牌均可解密。独立 API 未变更，调度保持关闭。

具体镜像、备份和验收见 [完成的发布记录](RELEASE_20261110.md)。切换后新库可合法产生新数据，不能继续把初始迁移回执当作实时镜像或自动同步机制。未来回滚先核对新写入。

## 回归

`backend/.venv/Scripts/python.exe -m pytest dev-tests/test_fin_daily_agent_migration.py -q`：**18 passed**；Ruff 检查通过。服务器真实 MySQL 已完成 DDL、数据、关联和重复执行验证，没有发起搜索、模型请求或积分扣减。

仓库要求的 `make -C backend test TEST_JOBS=1` 与 `make -C backend test-blocking-io` 已尝试；本机 Windows Make 使用 cmd，无法执行 Makefile 的 POSIX `test` 和 `PYTHONPATH=...` 前缀，因此这两项未实际运行测试，不声称框架全套回归通过。已使用 Python 直接执行相关回归。

代码适配回归：`test_fin_daily_agent_runtime.py`、`test_fin_daily_agent_migration.py`、`test_template_consent.py`、`test_share_layouts.py` 加上 backend/tests/test_financial_subscription.py 合计 **78 passed**。原有鉴权/SSO 核心回归及中间件、偏好、管理和初始化回归合计 **357 passed，26 skipped**（未配置的可选数据库测试跳过）。前端 `npm run build`（含 vue-tsc）通过。

新库的 21 个 ORM 模型已与真实 MySQL 字段只读核对，迁入的账户均可转换为框架 User，确认管理员用户名为 admin；没有重放旧扣款或自动处理 pending 订单。真实 MySQL 并发写回归尚未执行，需要显式一次性测试库，不能把本次只读核对或 SQLite 测试当成等价验证。

分享布局旧用例中“来源未确认不得出现”的断言与已存在的来源提示规则冲突，已调整为验证缺失 source_type 时展示 unknown 标记；未修改来源展示代码。

经用户授权，本地 news-report-agent-web/.env.local 复用测试管理员配置，并只读验证密码与迁入的 admin 账户哈希匹配；未修改数据库密码，不在文档或日志输出任何凭据。管理员仅供本地调试及账户管理，普通用户走平台授权。
