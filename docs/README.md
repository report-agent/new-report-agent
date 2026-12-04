# 财经日报项目阅读导航

当前产品后端在本仓库，Vue H5 在同级 `news-report-agent-web` 仓库。以下入口按实际工作组织；框架文档描述的通用能力不等于财经产品已开放的能力。

| 要做的事 | 先读 | 接着读 |
| --- | --- | --- |
| 第一次接手项目 | [产品 README](../README.md) | [产品架构与数据归属](FINANCIAL_DAILY_ARCHITECTURE.md) |
| 中文简短入口 | [README_zh](../README_zh.md) | [本次 Markdown 盘点与清理](DOCUMENTATION_MAINTENANCE.md) |
| 本地启动、调试和选择测试 | [本地开发指南](LOCAL_DEVELOPMENT.md) | [后端配置模板](../backend/.env.example)、[前端仓库 README](https://github.com/report-agent/news-report-agent-web) |
| 修改业务代码 | [根协作约定](../AGENTS.md) | [业务模块协作约定](../backend/prism_ext/AGENTS.md) |
| 修改框架 Gateway / Harness | [后端协作约定](../backend/AGENTS.md) | [框架架构](ARCHITECTURE.md)、对应模块的 AGENTS.md |
| 修改产品 H5 | [前端仓库及 README](https://github.com/report-agent/news-report-agent-web) | 前端 `src/services/` 数据接入层与 `src/types/` 契约类型 |
| 理解账户、手机号和平台 ID | [产品架构的身份部分](FINANCIAL_DAILY_ARCHITECTURE.md#账户与身份) | [新库迁移记录](FIN_DAILY_AGENT_MIGRATION.md) |
| 初始化或迁移新库 | [当前 MySQL 迁移手册](../deploy/MYSQL_MIGRATION.md) | [2026-11-10 迁移记录](FIN_DAILY_AGENT_MIGRATION.md)、[DDL](../deploy/sql/fin_daily_agent.sql) |
| 构建、发布和回滚 | [运维手册](../deploy/OPERATIONS.md) | [Jenkins 独立发布](../deploy/jenkins/README.md)、[部署细节](../deploy/DEPLOYMENT.md) |
| 核对本次实际发布 | [2026-11-10 发布记录](RELEASE_20261110.md) | 服务器 release.txt、容器 revision 和受限验收记录 |
| 盘点还有哪些 SQLite | [SQLite 审计及后续更新](SQLITE_AUDIT.md) | [当前存储边界](FINANCIAL_DAILY_ARCHITECTURE.md#存储边界) |

## 文档使用顺序

当前产品架构、业务代码和最新发布记录用于判断正在运行的产品。`docs/ARCHITECTURE.md`、`backend/docs/` 主要解释 deer-flow 通用框架；其中的 Next.js 前端、沙箱工具或其他功能不能直接作为本产品对外能力说明。

迁移行数和测试数量是带日期的验收快照，不是运行时常量。有核对价值的历史文档保留原执行事实，无引用且已被替代的过期方案按[清理记录](DOCUMENTATION_MAINTENANCE.md)移除；新规则在当前手册中维护。旧库名、旧邮箱账户和旧账本命令不得复制到新库执行。

## 维护规则

- 修改账户或业务字段：同步架构、迁移手册、协作约定和配置模板。
- 修改 API 或结构化对话块：同步两个仓库的接入说明及实际解析代码。
- 修改发布脚本：同步 `deploy/jenkins/README.md`，明确是否改变数据或配置。
- 纯文档修改核对相对链接、路径、命令和事实即可；无需触发真实生成、扣分或重建镜像。
- 文档只写占位符和受限备份位置，不写密码、平台令牌、私钥或备份内容。
