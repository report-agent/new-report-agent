# 财经日报 AI 智能体 · 中文入口

本仓库是基于 deer-flow 的财经日报后端与技能项目，产品前端为相邻 news-report-agent-web 的 Vue H5。完整产品介绍统一维护在 [README.md](README.md)，避免两个中文入口长期分叉。

## 当前结构

| 部分 | 当前实现 |
| --- | --- |
| 后端入口 | backend/prism_ext/server.py，包装 FastAPI Gateway 与 LangGraph 运行时 |
| 产品前端 | ../news-report-agent-web；本仓库 Next.js frontend 是保留的框架模块 |
| 产品账户与业务 | MySQL fin_daily_agent；用户 UUID 关联，平台组合身份唯一 |
| 登录 | 普通用户走平台手机号授权；管理员以用户名 admin 作受控调试/管理 |
| 积分 | 平台余额与扣减为准，本地保存事实流水和幂等回执 |
| 运行与记忆 | 原生 SQLite 线程/运行/checkpoint，文件记忆及 SQLite FTS5 |
| 部署 | 前后端独立构建，身份变更配套切换；本地和测试服调度关闭 |

产品对外能力以配置和 product_rules 为准：财经检索总结、三场日报、分享页、订阅。上游框架中的其他可选功能不自动成为本产品功能。

## 按工作阅读

- [文档总导航](docs/README.md)：接手项目的推荐顺序。
- [产品架构与身份/存储边界](docs/FINANCIAL_DAILY_ARCHITECTURE.md)。
- [本地启动、自测和排障](docs/LOCAL_DEVELOPMENT.md)。
- [当前新库迁移手册](deploy/MYSQL_MIGRATION.md)。
- [运维、备份与回滚](deploy/OPERATIONS.md)。
- [根协作约定](AGENTS.md)、[业务模块约定](backend/prism_ext/AGENTS.md)。
- [框架后端中文说明](backend/README_zh.md)、[框架架构](docs/ARCHITECTURE.md)。

框架功能深度文档仍在仓库内保留；上游介绍与贡献入口见 [deer-flow 官方仓库](https://github.com/bytedance/deer-flow)。历史发布与验收记录保留在 [docs](docs/README.md) 与 [deploy](deploy/OPERATIONS.md) 中，不与产品入口混用。
