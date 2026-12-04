# 数据来源标记与互联网免责声明

## 用户可见规则

| 后端来源值 | 展示 | 说明 |
| --- | --- | --- |
| mcp | 内部数据源 | 搜索服务确认来自采购数据源 |
| web | 来源于互联网 | 固定展示互联网免责声明 |
| unknown、缺失、其他值 | 来源未确认 | 提示核对原始来源，不推断为采购数据 |

互联网免责声明：

> 相关信息来源于互联网公开资料，未经独立核实，仅供参考，不构成投资建议，请以原始来源及官方发布为准。

标记逐条保留。混合报告同时显示两类来源，只对互联网资料附上相应说明；纯 MCP 报告不会显示
“来源于互联网”免责声明。已有的 AI 整理和投资建议提示继续适用。

覆盖对话搜索结果及回答、日报阅读页、资讯详情、八款分享页和长图，以及自定义模板。
数据库型分享由文章记录决定来源，前端提交的来源声明不能覆盖它；对话草稿依据真实
`web_search` 工具消息绑定来源，模型自行填入的 mcp 不能作为证明。

## 存储与兼容

`fin_article.source_type` 为 VARCHAR(16)，默认 unknown。新采集记录使用 Prism 返回的
`SourceType`；历史记录统一保留 unknown，不根据媒体、权威等级或 URL 批量推断为 MCP。
展示历史通过步骤保存来源集合；日报 JSON、文章 API 和分享接口透传该字段。

## 部署顺序

1. 在目标服务器备份部署配置和表结构信息，确认没有活动生成会话，调度保持 false。
2. 使用现有业务 MySQL 配置先预演，再执行只增加字段的迁移：

```powershell
$env:PYTHONPATH='backend'
backend/.venv/Scripts/python.exe backend/scripts/migrate_article_provenance.py
backend/.venv/Scripts/python.exe backend/scripts/migrate_article_provenance.py --apply
```

3. 从 test 分支重建后端，再重建独立前端。技能源和运行目录同步。
4. 核对容器 revision、调度关闭、页面来源标记。无需发起真实搜索验证，也不重置预算或积分。

业务初始化保留旧表兼容：缺少 source_type 时按相同 DDL 增加默认 unknown 的字段。
发布仍应先显式预演/迁移，避免在首个业务请求中执行 DDL。迁移幂等，不删除记录、不改正文或余额。

## 回归

- 后端 `dev-tests/test_source_disclaimer.py` 覆盖八种版式、纯 MCP、混合来源、未知来源、模型伪造标记、数据库分享来源及迁移幂等。
- 前端 `npm run test:chat-sync` 含来源说明单测；`dev-tests/chat_sync_ui_smoke.py` 验证对话中实际出现互联网说明。
- 全部使用模拟网络与隔离数据库。
