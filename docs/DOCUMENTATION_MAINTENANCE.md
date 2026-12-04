# Markdown 清理与维护记录

## 2026-11-10 源码文档盘点

清理前读取 agent 的 333 份 Markdown（95,235 行），以及 news-report-agent-web 的 3 份 Markdown；排除了虚拟环境、node_modules、Git 内部文件、被忽略的运行目录和下载副本。扫描 4,398 份可读源码/配置/文档，核对显式引用；没有用“没有链接”直接判断文件无用。

AGENTS.md、CLAUDE.md、SKILL.md、技能配套说明、许可证/安全政策、源码和测试显式引用的文档保留。框架、插件示例、测试/基准和历史设计按所属模块保留，不因为当前财经产品没开启就删除代码配套资料。

## 已删除的过期文件

| 原路径 | 清理依据 | 当前替代入口 |
| --- | --- | --- |
| docs/SKILL_NAME_CONFLICT_FIX.md | 无源码引用的旧方案/代码片段，不是已验证的当前实现说明；删除不表示该历史问题已修复 | 框架 skills 的 AGENTS.md 和现有源码/测试 |
| docs/category-push-plan.md | 旧分类时序和公共生成职责已变化 | 产品架构、daily_report/category_report/subscription |
| docs/subscription-user-identity-refactor.md | 旧方案要求外部 ID 作业务主键，与当前 UUID 契约冲突 | 当前账户/存储架构与新库迁移记录 |
| docs/plans/2026-04-01-langfuse-tracing.md | 一次性实施步骤，当前 tracing 配置、工厂、测试和模块说明已存在 | 后端 README 的 tracing 说明与 tracing 模块协作约定 |
| plans/subagent-card-runtime-metadata.md | 无引用的旧卡片实施清单，身份/运行说明由当前框架约定维护 | subagents 与前端模块 AGENTS.md |

上述文件清理前没有本地未提交修改，原文可从 Git 历史恢复。不删除对应源代码、技能、测试或配置。

## 压缩与修正

- 根 README_zh.md 改为当前财经产品的简短中文入口，统一链接到主 README 和专题文档；移除重复的上游宣传与失效多语言导航。
- CODE_CHANGE_SUMMARY_BY_FILE.md 被网关回归直接读取，保留文件并将逐行 diff 压缩为当前结构导航。
- 后端双语 README、框架前端 README、安装/发布入口标明适用范围，避免将默认邮箱存储和 Next.js 安装流程套用到财经产品。
- 上游存储适配器提案记录真实外部 PR 及审查历史，且主 README 有引用，继续保留。
- 文档回归发现 `.github/copilot-instructions.md` 原本缺失，补充指向根 AGENTS.md 的简短入口，避免复制整套规范；未修改测试来掩盖缺失。

## 验证结果

- 两仓库更新涉及的 255 处本地链接及目标锚点通过检查；无删除文档的遗留 Markdown 链接，代码围栏完整。
- 网关文档回归 `backend/tests/test_gateway_runtime_cleanup.py -k docs`：3 passed。
- 两仓库 `git diff --check` 通过；前端 `.env.example` 仅改注释，配置值不变。
- 更新文档未匹配本地配置中的长密钥/令牌值；未运行真实搜索、扣费或重建服务。提交与分支合并状态以 Git 记录为准。

## 后续规则

1. 产品状态和操作命令统一在 [阅读导航](README.md) 指向的当前手册维护。
2. 新增计划先写明状态、上下文、替代关系；实施完成后收敛到当前模块规范，不长期保留逐行 diff 副本。
3. 删除前检查 Markdown 链接、源码/测试文件路径引用和动态加载约定；不把零引用当作唯一删除依据。
4. 回归依赖的路径优先保留短入口；运行时技能或指令文件变更必须按功能变更单独评估。
5. 发布/备份/事故历史应明确日期和范围；保留有核对价值的记录，不让历史命令充当当前操作手册。
