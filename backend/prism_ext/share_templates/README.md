# 财经日报分享版式

八个 JSON 文件对应前端展示的八款默认模板。`page` 是完整单页，`item` 按真实资讯重复，
保留各自独立的版式、字号、背景和二维码页脚。正文自适应高度，不设置固定长图高度。

`share_layouts.py` 负责注入动态日期、标题、摘要、资讯、来源标识与二维码。
数据库分享的资讯标题链接到当前分享的 `/share/{share_id}/article/{article_id}` 站内详情，
文章归属和阅读授权由公开路由校验；历史文件型分享保持兼容。
所有文本转义后以 `@@字段@@` 单次占位符替换写入；动态链接限制为安全 HTTP(S) 地址，
不得把未经校验的外部原文地址直接作为数据库分享的资讯标题链接。
`Manrope.ttf` 为本地字体，渲染时内嵌，分享页面无需外部字体请求。

修改版式后应检查全部八款普通内容、长标题、空摘要、多分类以及长正文，
并在产物 PNG 底部解码二维码，确认其值等于当前生成结果的 `share_url`。

模板注册键以 `share.py` 的 `SHARE_TEMPLATES` 为准，JSON 文件随镜像发布。
验证入口见[本地开发指南](../../../docs/LOCAL_DEVELOPMENT.md#选择验证范围)：
版式运行 `dev-tests/test_share_layouts.py`，公开详情和授权运行
`dev-tests/test_share_routes.py`、`dev-tests/test_share_persistence.py`，均使用隔离存储与 mock。
