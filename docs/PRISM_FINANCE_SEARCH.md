# 财经 MCP 搜索请求约定

财经日报通过 Prism 的 `POST /api/search` 接入采购数据及互联网补全，沿用
`ResponseMetadata / Result.WebResults` 响应结构。供应商 MCP 的连接和 token 由搜索服务管理；
日报端只发送自己的 `PRISM_SEARCH_TOKEN`，通过 Bearer 请求头鉴权。

## 默认请求

```json
{
  "Query": "央行货币政策",
  "SearchType": "web",
  "Count": 10,
  "NeedSummary": false,
  "TimeRange": "OneDay",
  "Filter": {
    "NeedContent": false,
    "NeedUrl": true,
    "Sites": "",
    "BlockHosts": "",
    "AuthInfoLevel": 0
  },
  "QueryControl": {"QueryRewrite": false},
  "ContentFormats": "text",
  "intent": "finance",
  "data_domain": "finance",
  "sort_by": "time"
}
```

`intent=finance` 和 `data_domain=finance` 显式选择财经采购优先；采购不足时由 Prism
合并互联网结果，客户端不再发送第二次“降级搜索”。服务端仍可能提前启动互联网检索，
因此采购优先不代表每次都完全不使用网页或代理。当前接口没有仅采购源的请求开关。

| 调用场景 | 正文 | 时间范围 | 排序 |
| --- | --- | --- | --- |
| 固定早报 | 不请求全文 | OneWeek，再按业务跨日窗口过滤 | time |
| 固定午报、晚报 | 不请求全文 | OneDay，再按业务场次窗口过滤 | time |
| 对话资讯总结 | 默认不请求全文，可显式开启 | 默认留空；Agent 按问题指定 | hybrid |
| 洗稿入库 | 请求正文，保持已有行为 | 默认留空；明确日期由搜索服务解析 | hybrid |

财经 `OneDay` 指北京时间当天，不能用来完整覆盖昨晚到今早，也不是滚动 24 小时。
OneWeek/OneMonth/OneYear 是服务端时间档位，不是精确场次边界；实际文章仍须按发布时间筛选。
明确历史日期由查询词中的日期决定，来源缺失的发布时间不能据此证明符合场次时间。

`Count` 与服务端一致限制为 10–50；返回不足或为空时按实际结果继续处理，不自动补发请求。
`NeedSummary=false` 避免额外摘要阶段；日报自行汇总。`NeedUrl=true` 只要求非空链接，
不代表已检查链接可达性。`NeedContent=true` 也不保证拿到全文，正文不可得时可能退回摘要。

## 来源与追踪

- 对话工具保留原有 `query / total_results / results`，每条增加 `source_type=mcp/web/unknown`。
  仅依据响应的 `SourceType`；缺失或不认识的值标记 unknown，不能根据权威等级或 ID 猜测为采购源。
- 日报检索缓存及生成后的 `report_json` 保留 `source_type`，根据真实检索 URL 回填，
  覆盖模型自行声称的来源。后续来源展示更新在 `fin_article.source_type` 中持久化来源，
  历史记录默认 unknown，见 [来源展示及迁移](DATA_SOURCES.md)。
- 媒体名称 `source` 和采购途径 `source_type` 是两个不同字段；采购途径不是法律风险评级。
- 请求携带独立的 `X-Trace-Id` 与 `User-Agent: financial-daily-agent/1.0`。
  成功日志只记录 trace ID 及三类来源数量，不记录密钥、全文或用户查询。

## 验证与发布

```powershell
$env:PYTHONPATH='backend'
backend/.venv/Scripts/python.exe -m pytest dev-tests/test_prism_finance_contract.py dev-tests/test_search_budget.py backend/tests/test_financial_subscription.py -q
```

测试使用模拟 HTTP 与隔离数据库，不访问真实采购源或搜索服务。本次无需数据库迁移。
修改工具签名后须重新构建后端；技能源与运行目录同步。本地及测试服日报调度保持关闭，
既有预算、故障冷却、搜索检查点不重置；发布只能来自 test 分支。
