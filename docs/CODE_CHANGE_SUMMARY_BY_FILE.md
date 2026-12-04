# 网关运行结构与历史变更入口

原文件是一次工作区改动的逐行 diff 快照，已不适合描述当前代码。该路径仍被网关文档回归显式读取，因此保留为简短导航，而非删除或继续复制整段实现。

## 当前结构

- 产品入口为 prism_ext.server:app，底层 Gateway 内嵌 LangGraph-compatible 运行时。
- 请求的准入、SSE、取消与状态查询由 Gateway/RunManager 负责；浏览器通过产品代理访问。
- 原生运行库与产品 MySQL 用户/业务库是独立存储和事务边界。

## 当前说明

- [产品架构](FINANCIAL_DAILY_ARCHITECTURE.md)：业务服务、账户和存储边界。
- [框架架构](ARCHITECTURE.md)：通用 Gateway/Harness 组件。
- [后端协作约定](../backend/AGENTS.md)：运行生命周期和代码边界。
- [实际发布记录](RELEASE_20261110.md)：已发布版本与验收结果。

历史逐行变更使用 Git 按提交查看；本文不再保留会过时的补丁副本。回归入口为 backend/tests/test_gateway_runtime_cleanup.py。
