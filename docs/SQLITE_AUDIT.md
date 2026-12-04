# SQLite 使用审计与退出方案

审计日期：2026-11-10。代码基线：本地 `test` 的 `1088eeb`，审计时比已知 `origin/test` 落后 3 个提交。
本报告核对了源码、本地配置与本地 SQLite 文件；未连接测试服核实当前部署，也未访问真实业务 MySQL。
未修改运行配置、迁移数据、删除旧库、启动服务或发起模型/搜索请求。

> 后续更新：2026-11-10 已完成 `fin_daily_agent` 用户仓储代码适配。新版产品账户和偏好改由 MySQL 管理，以下“账户在 SQLite”的内容是审计时的旧版本状态；SQLite 仍承担运行与检查点、FTS5。测试服务器现已发布该版本并切库；原生运行 SQLite 与 FTS5 仍保留。详见 [迁移记录](FIN_DAILY_AGENT_MIGRATION.md)。

## 结论

1. 财经业务数据已经配置为 MySQL；框架原生持久化仍配置为 SQLite。这是两个独立存储层，不是 MySQL 故障后的回退。
2. 当前明确启用的 SQLite 用途包括框架主库和 DeerMem 记忆检索索引。任务连续性归档、AioSandbox 网络策略、示例和测试还保留其他 SQLite 路径，但不能全部算成当前生产依赖。
3. 可以把产品运行时改成完全不读写 SQLite，但当前代码无法仅靠配置实现“全部换 MySQL”。需要框架 ORM、LangGraph Checkpointer/Store、全文检索及数据迁移的配套适配。
4. 若目的是取消文件数据库，框架已有 PostgreSQL 路径，成本低于新增框架 MySQL；仍需单独处理 FTS5 和旧数据迁移。若目的是只运维一种数据库，则应建设完整框架 MySQL 后端。
5. 建议将目标定义为“产品运行时不使用 SQLite”，保留上游兼容代码、离线测试和受限旧备份；删除全部 SQLite 字样和依赖是另一项更大的工作。

## 当前数据流

```mermaid
flowchart TD
    Web[news-report-agent-web Vue H5] --> Gateway[FastAPI Gateway + prism_ext]
    Gateway --> Business[财经业务会话 business_db]
    Business --> MySQL[(MySQL 财经业务库)]
    Gateway --> ORM[框架账户 / 线程 / 运行 ORM]
    Gateway --> CP[LangGraph Checkpointer]
    Gateway --> Store[LangGraph Store]
    ORM --> SQLite[(deerflow.db)]
    CP --> SQLite
    Store --> SQLite
    Gateway --> Mem[DeerMem 长期记忆]
    Mem --> Facts[文件事实源 memory.json / facts]
    Mem --> Index[(SQLite FTS5 派生索引)]
```

H5 通过 API 访问后端；在本次检查的 `news-report-agent-web` API、store 与依赖清单中没有发现 SQLite/MySQL 客户端依赖。切数据库主要是后端工作。

## 使用位置与原因

| 部分 | 配置或路径 | 当前状态 | 保存内容及保留原因 | 退出方式 |
| --- | --- | --- | --- | --- |
| 财经业务库 | `prism_ext/business_db.py`、`database_providers.py` | 本地 `.env` 明确选择 MySQL，必需连接配置存在；未联网核实实例 | 资讯、日报与分类、订阅与推送、分享与访客、展示历史、计费回执与模板订单、内部平台令牌等 | 主路径已完成。SQLite 分支保留作显式兼容与隔离测试，没有连接失败自动切库逻辑 |
| 框架 ORM | `config.yaml` → `database.backend: sqlite` | 明确启用 | `users`、偏好、登录限流、`threads_meta`、`runs`、结果快照等；其他框架能力的表也随 schema 建立 | 已有 PostgreSQL 支持；MySQL 需新增完整适配 |
| 模型 Checkpointer | `runtime/checkpointer/{async_provider,provider}.py` | 跟随统一配置使用同一 `deerflow.db`；本地无独立旧 `checkpointer` 配置 | 模型消息、工具调用状态、检查点及待写记录，服务于继续对话、读取状态与恢复；不同于展示历史 | 接入兼容当前 LangGraph 版本的 MySQL Saver，覆盖异步 Gateway 与同步调用；迁移检查点 |
| LangGraph Store | `runtime/store/{async_provider,provider}.py` | 当前工厂选择 SQLite；本地 `store` 表有 0 行 | LangGraph 跨运行键值存储接口；它不是 DeerMem 的文件事实源 | 接入 MySQL Store，包括命名空间、批处理、筛选与分页等契约；空表也不代表可跳过运行时后端适配 |
| DeerMem 检索 | `memory.backend_config.retrieval_adapter: fts5` | 明确启用，发现索引文件 | `memory-fts5.sqlite3` 是由记忆事实文件构建的 FTS5/BM25 检索索引，可重建，独立于框架主库后端 | 改用自定义 RetrievalPort；或评估后将 adapter 置空使用已有 substring fallback，需验证中文检索质量 |
| 任务连续性归档 | `agents/task_continuity/archive.py` | `task_continuity.enabled: false`，本次未在运行目录发现归档库 | 按线程在 `task-history/history.sqlite` 存压缩前可引用原文，并用 FTS5 查询 | 保持关闭即可不产生该库；若未来开放，应实现替代存储及历史可达性、隔离、保留期与全文查询 |
| AioSandbox 网络策略 | `community/aio_sandbox/network_proxy.py` | 当前选用 LocalSandboxProvider，该组件不在所选沙箱路径 | 独立沙箱代理用 `/tmp/deerflow-network-policy.sqlite3` 保存网络策略 | 当前无需迁移；未来启用 AioSandbox 时单独处理策略存储 |
| 旧业务文件 | `backend/data/articles.db` | 文件仍存在；当前业务 MySQL 配置不会把它当运行数据源 | 旧账本/历史/资讯，迁移核对与回滚证据；存在文件不等于仍在写 | 核对迁移与保留要求后归档；不直接删除，不重新导入覆盖 MySQL |
| 示例、测试、基准 | `examples/`、`dev-tests/`、`backend/tests/`、通用适配包测试等 | 源码和隔离产物保留；本次未证明示例被加载 | SQLite 方便离线验证、兼容上游示例和方言行为 | 产品禁用可以与测试保留并存；真实 MySQL 并发与事务行为必须另做一次性库验证 |
| 运维辅助脚本 | 如 `backend/data/deploy-report-schedule.py`、`check-report-deploy-runs.py` | 发现直接读 `deerflow.db` 的逻辑；属于本地开发运维产物 | 发布前检查活动任务，脚本绕过了数据库抽象 | 切库时改用框架存储接口/受鉴权状态接口，确保读到当前权威运行库 |

框架库里存在某张表，不代表对应功能已经开启。例如当前 `run_events.backend: memory`，框架 scheduler 与 MCP tasks 关闭，`agent_storage.backend: file`；不能把相应空表统称为当前活跃 SQLite 写入。

## 本地文件核实

所有表信息与行数均使用 SQLite `mode=ro` 和 `query_only` 读取，未输出用户内容、令牌或连接密码。

| 文件 | 主文件大小（不含 WAL/SHM） | 核实结果 |
| --- | --- | --- |
| `backend/.deer-flow/data/deerflow.db` | 609,865,728 字节，约 581.6 MiB | `users=1`、`threads_meta=54`、`runs=142`、`checkpoints=7736`、`store=0`；含框架 ORM 与 LangGraph 的表 |
| `backend/.deer-flow/.retrieval/memory-fts5.sqlite3` | 573,440 字节 | 有 `memory_fts` 与 FTS5 辅助表 |
| `.deer-flow/.retrieval/memory-fts5.sqlite3` | 4,096 字节 | 根目录另有一份记忆派生索引；有 FTS5 表，不能仅凭主文件大小判断索引内容或活跃性 |
| `backend/data/articles.db` | 303,104 字节 | 有旧 `fin_article` 等业务表，`fin_article=108`；并非当前业务权威来源 |

根目录与 `backend/` 下同时存在运行产物，需要整理启动目录和绝对路径。框架 `sqlite_dir` 按 CWD 解析，记忆路径由 runtime home 等配置决定；本报告仅确认文件并存，不认定存在两个活跃服务。后续先核对每个进程的配置路径、CWD、DEER_FLOW_HOME，再决定保留与归档。

`backend/data/` 另有大量 `business.db`、`reports.db`、`store.db`，已识别到测试目录产物；部分历史测试目录权限不可读，本次未强行读取，也未做完整磁盘清理。

## 为什么业务迁到 MySQL 后框架还用 SQLite

此前业务适配的范围是 `prism_ext` 的财经模型，统一通过 `deerflow_storage.Database` 管理。框架使用独立的 `deerflow.persistence` ORM engine，以及 LangGraph 原生 Saver/Store，根本不经过业务 ProviderRegistry。

框架 `config/database_config.py` 仅允许 `memory/sqlite/postgres`，本地配置仍选择 SQLite。SQLite 保持了单机启动便利性和上游原生路径；框架当前已有的服务器数据库适配是 PostgreSQL。业务包拥有 MySQL Provider 并不自动让框架获得 MySQL 支持。

同时，DeerMem 的事实数据还是文件，FTS5 只是派生索引。即使把框架切到 PostgreSQL，记忆 FTS5 也会继续使用 SQLite。取消 SQLite 与“所有持久化都放 MySQL”不是同一个目标，后者还包括记忆文件、分享 HTML/PNG/JSON、代理定义等额外工作。

## 全量迁到 MySQL 的实质障碍

### 1. 后端配置与连接工厂尚不支持

`DatabaseConfig(backend='mysql')` 在当前代码中被 Pydantic 校验拒绝。框架 `persistence/engine.py` 同样只有 memory/sqlite/postgres 分支。现有业务 PyMySQL 连接为同步路径，不能直接替换框架异步 ORM engine；需确定异步驱动、同步路径、连接池、超时、事务隔离及 bootstrap 生命周期。

### 2. 部分唯一索引不能直接照搬

针对实际 `RunRow` 模型的 `uq_runs_thread_active` 做了离线 DDL 编译：

```sql
-- SQLite / PostgreSQL：只限制活动任务
CREATE UNIQUE INDEX uq_runs_thread_active ON runs (thread_id)
WHERE status IN ('pending', 'running');

-- 当前同一 SQLAlchemy Index 按 MySQL 方言编译的结果：条件丢失
CREATE UNIQUE INDEX uq_runs_thread_active ON runs (thread_id);
```

后者会禁止同一线程保存第二条运行记录，已完成任务也会占用唯一性，直接破坏连续对话。调度活动任务、渠道身份等还有类似条件索引，需要逐项设计 MySQL 等价约束，例如可空生成列加唯一索引或单独的活动占位表，并做并发回归。

### 3. SQLAlchemy 不等于所有数据库自动兼容

源码中存在 SQLite/PostgreSQL 专用 upsert、`UPDATE ... RETURNING`、`julianday`/`clock_timestamp`、advisory lock，以及仅为这两种方言实现的 JSON 类型匹配。例：

- `persistence/run/sql.py` 的变更序号分配直接拒绝其他方言，且依赖更新返回值。
- `persistence/json_compat.py` 对其他方言直接抛 `NotImplementedError`；需保持 JSON 缺失/null/bool/数值的区分。
- notification、用户偏好、渠道租约等写入使用 SQLite/PostgreSQL 的冲突处理。
- `app/gateway/deps.py` 的多实例启动约束明确要求 PostgreSQL；支持 MySQL 后还需相应调整并验证。

上述行为涉及请求幂等、身份归属、任务取消、租约和调度互斥，不能只验证“建表与插入成功”。认证仓储虽名为 `SQLiteUserRepository`，实际由框架 session factory 驱动且包含 PostgreSQL 分支，名称本身不是需要另迁一个库的证据。

### 4. LangGraph Checkpointer / Store 是另一套接口

当前同步/异步 provider 只实现 memory/sqlite/postgres。需要评估可用 MySQL 实现对锁定 LangGraph/Checkpoint 版本、序列化、待写数据、namespace、checkpoint ID、删除及 full/delta 模式的兼容性；不能仅确认第三方包名称存在。

直接拷贝 SQLite checkpoint 表到 MySQL 不保证目标 Saver 能读取。必须通过其数据布局/接口迁移并验证原线程能加载、继续提问、恢复工具状态，不能只保留一份看得见的聊天正文。

### 5. FTS5 全文检索需要替代

MySQL FULLTEXT 与 SQLite FTS5 的 MATCH、分词和 BM25 排序语义不同。可以给 DeerMem 实现 MySQL RetrievalPort，也可以暂时关闭 adapter 走现有 substring fallback；后者保留事实文件和基础查询，但需要接受并测量检索能力变化，不能宣称等价替换。

任务连续性与网络策略路径当前未启用，可以暂时不迁，但若要求以后也绝不产生 SQLite，应在启动时明确阻止启用这些未适配路径。

### 6. 数据身份与运维链路必须一起迁

框架账户/线程/运行标识与 MySQL 的内部平台身份映射、展示历史和提交回执互有关联。迁移应保持原 ID、owner、thread/run 关系、幂等键与状态；不能通过重新创建账户或空库启动代替迁移。

已有 `migrate_financial_mysql.py` 只迁财经业务数据，不承担框架账户、运行、LangGraph checkpoint/Store 的搬迁。Alembic 的 schema 升级也不等于跨数据库复制业务记录。本次未发现可直接覆盖这整个范围的现成迁移工具。

## 三种可选目标

| 目标 | 工作范围 | 判断 |
| --- | --- | --- |
| 财经业务强制 MySQL，暂保留框架 SQLite | 整理旧文件、路径、备份和运行审计；产品层明确存储边界 | 最快消除误解，但未消除框架单机文件库限制 |
| 运行时取消 SQLite，接受 MySQL + PostgreSQL | 框架走现有 PostgreSQL；迁移 ORM/Checkpoint/Store；替换或关闭 FTS5；限制未适配的可选组件 | 取消框架 SQLite 的较低改造成本路线，但增加 PostgreSQL 运维，且旧数据迁移仍须开发与验收 |
| 运行时只保留 MySQL 一种关系数据库 | 新增框架 MySQL、Saver、Store、检索适配、数据迁移及运维检查 | 技术上可做，属于框架级工程；若统一数据库是硬要求，采用这条分阶段路线 |

## 建议执行顺序与验收

1. **先固定边界与路径。** 列出本地/测试服每个实际进程采用的 config、runtime home 与数据库身份，统一启动入口；旧库只归档不覆盖权威数据。把发布前活动任务检查从硬编码 SQLite 改为读取实际运行库。
2. **若选择 MySQL，先做隔离适配验证。** 新建明确的一次性 MySQL 库，证明原生运行约束、重复请求幂等、变更序号、JSON 条件、Saver/Store 往返可用，再决定完整实施。保持框架与业务的包依赖方向，不把 prism_ext 环境约定塞进 harness。
3. **实现完整支持并补并发测试。** 覆盖同步/异步 API、DDL/迁移、账号归属、同线程多轮、同线程并发准入、取消、重启恢复、租约竞争、检查点 full/delta。MySQL 事务结果未知时不自动重放扣费或写事务。
4. **开发可预演、可核对的数据搬迁。** 停止原库写入，先备份，按 ID/关联/状态核对；框架与 MySQL 财经业务依旧是独立事务边界，统一数据库类型不自动消除原有回执协调问题。
5. **处理派生检索和可选入口。** 从事实源重建新索引；当前未启用的 SQLite 组件保持关闭并加明确信息。测试仍可使用 SQLite，但必须同时有真实 MySQL 的相关回归。
6. **先切测试服、再决定正式迁移。** 配置错误必须拒绝启动，不静默回退 SQLite。验收原用户可登录、原会话可继续、断线只读恢复、积分不重复扣减、分享和订阅关系完整。核对进程不再打开/创建 SQLite 文件。
7. **最后决定清理源文件与依赖。** 保留受限备份与回退窗口；删除 `aiosqlite`、SQLite Saver、上游兼容分支属于额外范围，需同步处理测试、示例、基准与后续上游更新。

## 本次验证与限制

- 静态扫描产品扩展、框架 ORM、运行时 Saver/Store、记忆、可选组件、示例和运维脚本。
- 解析了本地非敏感配置项，并只检查业务连接字段是否存在，未展示连接参数与密钥。
- 只读查看本地数据库 schema 与选定行数；未把本地数据推断成测试服最新数据。
- 使用实际 RunRow 索引进行 SQLite/PostgreSQL/MySQL DDL 编译，并验证框架拒绝 mysql 配置；未连接任何数据库执行这些 DDL。
- 本次为架构与数据位置审计，无应用代码变更，未运行全量测试或发起迁移。

建议：可以推进“运行时全量 MySQL”，但应先完成上述第 2 步的框架适配验证；在验证通过前，不修改现网 `database.backend`，也不删除 `deerflow.db`。
