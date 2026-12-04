# 2026-11-02 业务 SQLite → MySQL 历史记录

> 历史归档：下文保留旧账户、余额表及全局订阅结构下的原说明，不能作为当前 fin_daily_agent 的操作手册。当前入口见 [MySQL 迁移手册](MYSQL_MIGRATION.md)。旧脚本已限制新库写入，不要删除保护或复制本归档中的覆盖/退款命令执行。

# 财经业务数据迁移到 MySQL

## 适配层架构

业务调用方（洗稿、日报、积分、历史）→ `business_db.py` 业务模型与初始化回调 →
独立工作区包 `deerflow_storage.Database` → MySQL 或 SQLite。
`prism_ext/database_providers.py` 仅将原环境变量转换成显式 `DatabaseConfig`，并保留旧订阅导入。
通用包安装与 API 见 [包说明](../backend/packages/storage-adapters/README.md)。
MySQL 是新增适配器，不替换 deer-flow 原生 SQLite 实现。新增其他业务后端可实现
`DatabaseProvider` 接口并调用 `register_provider()`，不需要修改业务模块。
共享模型使用方言类型映射，使 MySQL 长文本和 SQLite TEXT 保持兼容。

扩展新适配器时，实现 `url()` / `engine()` / `upsert()` 并在数据库实例创建前注册到
`ProviderRegistry`；业务侧保留 `register_provider()` 桥接。还需补齐模型类型映射、兼容 DDL 和迁移验证。
仅注册适配器并不自动提供其他数据库的完整兼容能力。

当前产品部署默认选择 MySQL；旧环境明确选择 `BUSINESS_DB_BACKEND=sqlite` 后仍可运行。
选定的后端与 URL 不一致会报错；任何连接故障都不会触发跨数据库回退。

SQLite 兼容配置示例：`BUSINESS_DB_BACKEND=sqlite`，可选
`BUSINESS_DB_URL=sqlite:///C:/data/articles.db`（Windows）或
`BUSINESS_DB_URL=sqlite:////srv/fin-daily/articles.db`（Linux）；省略 URL 时使用 `backend/data/articles.db`。
切换前清除与所选适配器冲突的旧 URL 配置；环境切换不会自动复制数据。

## 数据范围

以下业务表共用同一 MySQL 配置：`fin_article`、`fin_day_report`、`fin_credit_account`、
`fin_credit_record`、`fin_ui_conversation`、`fin_ui_conversation_turn`、`fin_template_order`、
`fin_report_subscription`，以及搜索预算修复新增的 `fin_report_generation_budget`。
后者保存日期/场次、尝试次数、运行标记及搜索/草稿检查点，不覆盖已有日报、积分或资讯。
原洗稿库的 `fin_article` 不会重建或清空，只补充 `category`、
`keyword`、`rewritten` 字段以及业务查询所需索引。分类回填只修改空分类。

这是财经业务数据库迁移。框架身份/运行/checkpoint 存储是独立层，原生支持 SQLite/PostgreSQL，
并不支持 `database.backend: mysql`。请保留框架配置与其数据挂载。

## 连接配置

在服务器已有的 `backend/.env` 中配置：

```dotenv
BUSINESS_DB_BACKEND=mysql
DB_HOST=<MySQL地址>
DB_PORT=3306
DB_USER=<业务账号>
DB_PASSWORD=<密码>
DB_NAME=<原洗稿数据库>
```

也支持 `BUSINESS_DB_URL=mysql+pymysql://...`，或兼容旧字段 `ARTICLE_DB_URL`，连接串中的
特殊字符必须编码。分字段配置由 SQLAlchemy 负责处理密码。环境文件不提交 Git。
MySQL 账号需具备业务表的读写、建表、加字段和建索引权限，数据库本身应预先存在。

## 迁移流程

1. 停止旧后端写入，并备份 `backend/data/articles.db`（含 WAL 的一致性备份）、
   `backend/data/report_subscriptions.json`；现有 MySQL 使用原有备份流程备份。
2. 更新代码并安装锁定依赖（包含 PyMySQL RSA 认证支持），或重建后端镜像。
   通用包抽离后执行 `cd backend && uv sync --locked`，镜像需包含
   `backend/packages/storage-adapters/`；原配置字段与业务库不变，无需为本次抽离重复迁移数据。
3. 在 `backend` 工作目录预演，再执行：

```bash
python -m scripts.migrate_financial_mysql --source data/articles.db
python -m scripts.migrate_financial_mysql --source data/articles.db --apply
```

迁移默认不写数据，`--apply` 才会初始化兼容表结构并写入。资讯按 URL 哈希去重，保留目标库
原记录；其他业务表保留主键与账本余额，发现同主键不同数据会中止。已有订阅设置不会被覆盖。
旧 SQLite 和 JSON 文件保留供核对，不再作为运行时数据源。

MySQL DDL 会自动提交：新增字段/表即使后续迁移失败也可能保留，脚本不会回滚或删除原有表。
数据写入在一个事务内；失败后修复原因再预演。迁移完成后，业务继续写入 MySQL，旧 SQLite
快照会过时，不应未经核对再次导入或用旧账本覆盖新余额。

### 开发数据与测试服发生分叉

默认模式遇到业务主键冲突会中止。只有负责人明确确认“以测试服为准”时，才能在测试服内使用：

```bash
python -m scripts.migrate_financial_mysql --source data/articles-before-mysql.db \
  --apply --authoritative-business --target-backup data/mysql-business-before-switch.json
```

此模式先在服务器创建仅负责人可读的目标业务数据备份（路径必须不存在），再在单个事务中
用测试服快照替换非资讯业务表。`fin_article` 始终按 URL 合并，不清空原洗稿资讯；已有 MySQL
账本不会未经授权被替换。备份和迁移均在服务器完成，不需要把数据库下载到开发机。

## 部署与验收

服务器迁移的是**服务器自身**的 SQLite 数据，不能用开发机数据库替换测试服账本和会话。
Compose 已通过 `env_file: backend/.env` 注入配置，更新环境变量后重建/重建容器，
不能只重启旧容器。完成迁移后启动新版后端：

```bash
docker compose up -d --build backend
docker compose ps
```

检查首页分类、日报、积分余额、历史会话、订阅接口，确认返回既有数据；变更订阅后重启服务，
确认开关仍保留。框架账号和 checkpoint 继续使用原挂载目录，避免重新初始化管理员。

日报调度默认关闭；测试服与本地共库开发保持 `DAILY_REPORT_SCHEDULER_ENABLED=false`。
如后续恢复定时采集，只能显式指定一个实例开启；迁移、回滚脚本不得自行恢复为 true。
开启后仅固定获取分钟尝试采集，失败不自动重试，人工重试仍受持久预算约束。

连接池容量及连接/socket 超时通过 `BUSINESS_DB_*` 配置，默认值见 `.env.example`。
故障报错不会重放写事务或切换数据库；超时后先按请求 ID 核对提交状态。
进程中断后的模板订单可按 [恢复步骤](DEPLOYMENT.md#64-中断模板订单恢复) 停写预演、核对产物，
无需再次迁移数据。恢复工具默认不修改账本，不按等待时长直接退款。

## 测试服执行记录（2026-11-02）

- 已在现有测试服部署目录完成更新，业务明确启用 `BUSINESS_DB_BACKEND=mysql`。
- 后端使用 `fin-daily-backend:mysql-20261102` 的最终适配器代码层，运行标签为 `latest`；
  旧镜像保留为 `fin-daily-backend:before-mysql-20261102`。
- 根据负责人确认，非资讯业务数据以测试服停写快照为准，原洗稿库资讯按 URL 合并保留。
  备份均在服务器内，未下载业务数据库。
- 原环境备份：部署目录下 `deployment-backups/20261102-102644/backend.env`。
- 原 SQLite 快照：`backend/data/articles-before-mysql-20261102-102644.db`。
- 切换前 MySQL 非资讯业务备份：`backend/data/mysql-business-before-20261102-102644.json`。
- 验收：容器 healthy；登录、资讯、积分余额、日报、订阅、会话接口返回 200；
  账本余额和流水、历史会话与测试服快照一致。适配器与业务回归共 25 项通过。

切换后发生的新写入以 MySQL 为准；需要回滚时先核对新产生的业务数据，不能直接恢复旧
SQLite 快照并覆盖后续账本。备份文件包含业务数据或配置，仅保留在受限服务器目录。

## 通用存储包部署记录（2026-11-02）

- `codex/storage-adapters` 已快进合并并推送到内部 `master`，业务代码版本为 `e6db899`。
- 测试服后端已重建为 `fin-daily-backend:storage-e6db899-20261102-111919`，运行标签 `latest`。
  基于已验证的浏览器/数据库依赖镜像层重建，复制业务代码并离线安装通用包 wheel；没有修改运行中容器源码。
- 回滚镜像：`fin-daily-backend:before-storage-e6db899-20261102-111919`。
- 原配置留在部署目录 `deployment-backups/20261102-111919/backend.env`；业务快照
  `backend/data/storage-before-20261102-111919.json` 仅保存在服务器，未下载。
- 未再次迁移数据库，也未执行中断订单退款或恢复。积分账本、会话、模板订单及订阅与切换前一致。
- 验收：后端 healthy；登录及积分、资讯、日报、订阅、会话接口均成功。前端镜像沿用现有版本。

## 日报搜索额度修复部署记录（2026-11-02）

> 以下为历史执行记录；2026-11-06 起测试服调度保持关闭，不沿用当时恢复 true 的操作。

- 已部署业务代码 `139fef9`，镜像 `fin-daily-backend:search-budget-139fef9-20261102-183223`。
  回滚镜像为 `fin-daily-backend:before-search-budget-139fef9-20261102-183223`。
- 服务器内备份：`deployment-backups/20261102-183223/backend.env`、
  `backend/data/storage-before-20261102-183223.json`；没有下载业务数据或覆盖既有账本。
- 首启新增 `fin_report_generation_budget`。今天三个旧 failed 场次按保守策略封存为预算耗尽，
  未触发搜索。之后恢复 `DAILY_REPORT_SCHEDULER_ENABLED=true`，明确配置每场每天 2 次、
  重试间隔及搜索故障冷却各 600 秒。当地新日期使用新预算，不回补旧失败场次。
- 后端 healthy，积分/资讯/日报/订阅/会话接口 200；账本、历史与订阅保持一致。
  恢复调度后当前容器日志未出现新的搜索失败或日报失败记录；这不是上游 500 已恢复的证明。
- 后续根因确认：负责人确认本次搜索服务 HTTP 500 是代理额度耗尽。日报侧修复限制重复调用，
  不代表代理额度已恢复；补充额度并核对搜索服务健康后，仍保留持久预算、冷却和检查点复用。
- 离线回归 73 项通过；独立 MySQL 预算并发/检查点验证通过。原洗稿仓库另有环境配置及
  客户端冷却修复（`afc7e14`、`1acf55e`），该代码已推送，但不在本次后端镜像部署范围内。


## 跨设备会话新增表（2026-11-05）

`fin_chat_submission` 由业务初始化创建，主键为用户/请求编号的哈希，保存请求指纹、预留积分、
准入状态和框架 run_id，不改已有账本。预留与扣分同事务，明确拒绝的退款只发生一次。
结果未知的 reserved 记录须用原编号核对框架幂等记录，不能直接删除、重扣或退款；
框架存储和业务库仍是独立事务边界。SQLite 回归不等同于真实 MySQL 验证。
