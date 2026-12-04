# 当前 MySQL 数据与迁移手册

当前产品账户和业务库是 `fin_daily_agent`，不同环境按服务器地址隔离。2026-11-10 测试服已完成切换；实际记录见 [发布核对](../docs/RELEASE_20261110.md)，数据模型见 [产品架构](../docs/FINANCIAL_DAILY_ARCHITECTURE.md)。

## 当前数据范围

账户、平台身份与资料、令牌密文、偏好和财经业务共用 MySQL。业务所有权统一指向 fin_user.id UUID；平台组合身份唯一。平台是余额与实际扣分的权威源，本地保留流水、订单、准入回执和权益，不保留本地余额表。

框架线程、运行、checkpoint 和 FTS5 仍有 SQLite，文件记忆、分享 HTML/PNG 和 OBS 对象也需独立保留。通用包支持显式 SQLite fixture，不表示整个产品可切回 SQLite 账户。不能配置 `config.yaml database.backend=mysql`。
以下业务表共用同一 MySQL 配置：`fin_article`、`fin_day_report`、
`fin_credit_record`、`fin_ui_conversation`、`fin_ui_conversation_turn`、`fin_template_order`、
`fin_subscription`、`fin_push_task` 等。`fin_day_report` 以日期/场次/文章类型为主键，
统一保存状态、尝试次数、运行标记及搜索检查点，不再使用 `fin_report_generation_budget`。
旧日报结构须在启动前完成改造，代码不迁移旧状态或预算历史。
`fin_report_config` 保存质量配置及主检索/分类补抓关键词，启动只补缺失配置，不覆盖已有值。
原洗稿库的 `fin_article` 不会重建或清空，只补充 `category`、
`keyword`、`rewritten` 字段以及业务查询所需索引。分类回填只修改空分类。

原 `fin_hzy_identity` 已合并；`fin_credit_account`、全局 `fin_report_subscription` 及冗余订阅身份列不进入当前结构。22 张表及迁移时行数见 [迁移记录](../docs/FIN_DAILY_AGENT_MIGRATION.md)。

## 配置与启动

```dotenv
GATEWAY_USER_REPOSITORY=prism_ext.user_repository:MySQLUserRepository
BUSINESS_DB_BACKEND=mysql
DB_HOST=<当前环境地址>
DB_PORT=3306
DB_USER=<账号>
DB_PASSWORD=<密码>
DB_NAME=fin_daily_agent
DAILY_REPORT_SCHEDULER_ENABLED=false
```

连接串优先级：BUSINESS_DB_URL → ARTICLE_DB_URL → DB_*；切库时同步检查实际 URL 的数据库名。MySQL 缺失或不可达会失败，不回退旧库或 SQLite。账户仓储选择与原生运行库是独立配置。

初始化会注册全部业务模型、创建缺失表及已实现的兼容列/索引；不会把旧邮箱数据自动转换为 UUID。空库也不会自动产生管理员，首次初始化通过 username/password 入口原子创建；迁入管理员已经存在。

## 什么时候需要迁移

| 场景 | 处理 |
| --- | --- |
| 当前版本普通业务代码更新 | 按发布流程更新，不重跑初始数据导入 |
| 同一旧 MySQL 实例的 daily_report → 新 fin_daily_agent | 使用 migrate_fin_daily_agent.py，先停写/备份/预演 |
| 目标已独立接受新用户、流水或分享写入 | 先核对两边权威数据与增量，不覆盖或删除迁移回执 |
| 新服务器、相同库名、跨 MySQL 地址 | 需要独立的受控复制/恢复方案，保留密钥及产物；当前脚本没有独立目标地址参数 |
| 历史 SQLite → 旧业务 MySQL 方案 | 仅查阅 [2026-11-02 归档](MYSQL_MIGRATION_20261102.md)，不对新库运行旧脚本 |

## 首次准备新库的流程

迁移脚本读取**旧源库配置**和服务器真实框架 SQLite，投影到同一 MySQL 实例的 fin_daily_agent。源与目标库名必须不同；当前运行 env 已指向新库，不能直接拿它当源环境重跑。

1. 核对全部相关写入入口、活动运行、日报预算和未收口准入；暂停旧写入后保持维护窗口。
2. 在服务器受限目录备份旧 env、原生 SQLite 一致性快照及业务快照。备份不下载到开发机。
3. 使用明确选定的源环境，在已安装依赖的后端工作目录运行预演。私有配置的载入由运维入口负责，避免在命令行或日志传密码。

```bash
# 仅适用于已选择旧源库环境的服务器迁移进程
cd /app/backend
.venv/bin/python scripts/migrate_fin_daily_agent.py \
  --framework-db /app/backend/.deer-flow/data/deerflow.db

# 核对预演后，才应用到独立目标；备份目录须受限
.venv/bin/python scripts/migrate_fin_daily_agent.py \
  --framework-db /app/backend/.deer-flow/data/deerflow.db \
  --backup-dir /app/backend/.deer-flow/migrations/fin_daily_agent \
  --apply
```

4. 核对 UUID、平台唯一绑定、业务外键、逐表行数与内容指纹；提交后再用新事务验证。MySQL DDL 可能已自动提交，数据事务失败不代表所有 DDL 都撤销。
5. 只在源快照和目标准备数据仍一致、备份完整时切换必要的 env 字段及配套前后端镜像。
6. 验收后把新库视为当前权威库。旧库保留用于核对，不自动同步、不把旧源数据继续覆盖回来。

脚本默认预演，拒绝非空未知目标、同名源目标和身份冲突。已应用回执会验证初始快照；当前运行后的目标合法发生变化时，复跑报错是保护，不是要求清空目标或删除回执。

## 明确保留和排除的数据

保留：服务器账户原 UUID、管理员密码哈希与 token_version、令牌密文、资讯与日报、预算/缓存、积分事实、模板订单、订阅、分享与访客记录。历史 pending 模板订单原状态保留，不发起生成、扣费或退款。

排除：旧 UI 展示对话与轮次、旧 chat submission；不复制框架线程/运行/checkpoint 到 MySQL，不迁入独立 API 项目的整数用户体系、本地余额或旧全局订阅表。

两个无法匹配当前账户的历史业务所有者保留原 UUID、禁用归档，不按邮箱或手机号重新分配归属。共享旧库中其他项目的表不是本项目清理范围。

## 验收与回滚

- 检查实际 DB_NAME、仓储类、调度关闭状态和两个容器 revision，不只检查构建是否成功。
- 登录及 me、资讯、日报、订阅、分享列表和历史只读接口通过；陌生/不存在分享拒绝。
- 平台令牌密文能用服务器保留的密钥解密，不输出明文；异机密钥不同则用户重新授权。
- MySQL 快照、原生运行库、文件产物和 OBS 分别纳入备份。切换后有新写入时先处理增量，不能简单恢复旧快照。
- 详细回滚步骤和限制见 [运维手册](OPERATIONS.md#回滚)。真实 MySQL 并发验证需要一次性测试库，不能把业务库当 fixture。

## 通用适配包

业务模型/初始化归 business_db，环境桥接归 database_providers；连接、事务和方言归独立 [deerflow-storage-adapters](../backend/packages/storage-adapters/README.md)。MySQL 引擎使用 READ COMMITTED，连接/socket 超时不保证事务未提交，不自动重放扣费或生成写事务。
