# 财经日报运维手册

本手册面向当前 MySQL 无邮箱账户版本。安装和容器细节见 [部署文档](DEPLOYMENT.md)，旧库迁移见 [当前迁移手册](MYSQL_MIGRATION.md)。

## 已发布基线

2026-11-10 测试环境已完成前后端构建和切库：

| 项目 | 已验收值 |
| --- | --- |
| 测试入口 | `http://<your-server-ip>:8080/daily-report/` |
| 部署目录 / Compose 项目 | `/opt/web/fin-daily` / `fin-daily` |
| 后端代码 | `df0637a95e08f8e210766363c90a1b8872d56bb1` |
| 前端代码 | `2a80cebce174bfb70fb62dadbad1de3a69e79939` |
| 数据库 / 账户入口 | `fin_daily_agent` / MySQL `fin_user` |
| 日报调度 | `DAILY_REPORT_SCHEDULER_ENABLED=false` |
| 组件 | `fin-daily-backend-1`、`fin-daily-web-1`；独立 `fin-daily-api` 未变更 |

这是该次发布快照。后续以容器 revision 和最新服务器 release.txt 为准；[本次发布记录](../docs/RELEASE_20261110.md) 保存具体镜像及备份位置。

## 配置职责

| 配置 | 维护内容 | 生效方式 |
| --- | --- | --- |
| 服务器 `backend/.env` | DB、用户仓储、搜索、平台、OBS、调度 | 更改后重新创建 backend；restart 不更新已注入环境 |
| 服务器根 `.env` | Compose 参数及受控测试用前端构建参数 | 前端 VITE 参数变化需重建 web |
| 根 `config.yaml` | 模型和工具注册、原生运行库 | 依功能的热加载约定；运行库等启动快照配置需重启 |
| `fin_report_config` | 已注册的日报运行开关、评分批次 | API 管理，运行时读取实际表值 |
| `.env.fin_daily_agent` | 历史迁库准备副本 | 不会自动替代生效 env，也不是后续配置的权威副本 |

实际连接优先级是 BUSINESS_DB_URL → ARTICLE_DB_URL → DB_*。各环境保持相同库名，按地址隔离。更改配置时只调整本次必要字段，保留当前服务器的其他设置和 JWT 密钥。

平台手机号登录与管理员登录是两条入口：平台用户按平台 ID 绑定，管理员用户名为 admin；不要用旧邮箱登录或为平台用户配置本地密码。`VITE_*` 参数会编入 JS，BuildKit secret 仅保护构建时传参，不会让编译结果中的值变成秘密。

## 日常只读检查

在已有部署目录执行，不打印完整 env 或 Docker 环境数组：

```bash
cd /opt/web/fin-daily
docker compose ps
docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' fin-daily-backend-1
docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' fin-daily-web-1
docker exec fin-daily-backend-1 curl -fsS http://127.0.0.1:8001/health/ready
curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/daily-report/
```

readiness 反映框架持久化、检查点和流桥等探测；产品业务 MySQL 另有启动验证。不能把 ready=200 当作所有外部服务与真实生成链路均可用。

登录后检查 me、资讯、日报、订阅、分享列表、展示历史及所有权拒绝路径。只读验收不执行真实对话、模板生成或积分扣减。平台令牌兼容验证只报告解密成功数量，不打印明文。

## 普通代码发布

1. 分别拉取两个仓库远端，保留协作者更改，处理适配冲突后本地自测和审查。
2. 按本次授权的分支流程提交、推送和合并；核对服务器将构建的准确 test SHA。
3. 使用 [Jenkins 独立脚本](jenkins/README.md) 的构建规则，前后端分别归档、构建和切换；共享发布锁防止同机任务相互覆盖。
4. 所有必需镜像构建成功才进入配套切换。单独发布一个组件时不顺带重建另一个。
5. 对照容器 revision、前端资源类型和代理后的只读 API 验收，保存 release.txt。

新用户契约与旧邮箱版本不兼容，不能把新前端和旧后端长期混用。schema、身份或协议变更使用维护窗口协调两个组件；纯文档变更无需构建和服务更新。

## 数据切换与备份

2026-11-10 切换已完成，正常发布无需重跑数据迁移。将来新环境首次迁移时：

1. 明确源和目标，确认目标未成为独立写入的权威库；先预演，不覆盖已变化的迁移目标。
2. 在维护窗口暂停测试入口，确认没有运行中的生成任务，再停止全部相关旧写入。
3. 通过只读一致性快照、UUID/关联校验和逐表内容指纹做最终核对；差异不明就恢复旧服务并调查。
4. 在服务器受限目录备份当前环境、MySQL 业务快照、原生 SQLite 一致性快照及密钥/产物相关文件。备份不下载到仓库。
5. 更新必要的 DB/仓储选择参数后配套切换，保留旧配置和旧镜像；验收通过后写发布记录。

SQLite 主文件可能仍有 WAL 写入，不能把在线复制一个 .db 文件当成一致性备份。MySQL 和原生运行库也不是同一事务，维护窗口与最终核对不能省略。

## 回滚

| 情况 | 处理 |
| --- | --- |
| 构建失败 | 保留原容器和配置，不切换 latest、不迁移数据 |
| 新版本启动/验收失败，尚未接受新业务写入 | 恢复对应配置与两个旧镜像，重新创建受影响组件并复核代理 |
| 新库已接受新登录、流水、订阅或分享写入 | 先暂停入口、备份两边并核对增量；不能只换旧镜像指回旧库 |
| 运行库/密钥损坏 | 结合一致性备份、JWT/平台令牌和现有运行状态处理，不单独重建账户或更换密钥 |

回滚只操作本次发布组件，不停止独立 API、搜索服务或 Docker 守护进程。完整日志和私有备份保留在 release 目录，向外汇报时只给状态、版本和非敏感路径。

## 故障定位

| 表现 | 核对路径 |
| --- | --- |
| 启动拒绝库名/字段 | 高优先级 URL、DB_NAME、仓储选择及旧邮箱 schema；不要关闭校验回退旧库 |
| 本地管理员 401 | username=admin、当前环境密码、禁用状态及 token_version |
| 平台回调失败或令牌失效 | 授权码有效期、平台 msg、Host 头、原 JWT 派生密钥；不打印 code/token |
| 分享列表/统计 500 | 查当前路由与模型字段；所有权 helper 仅返回 UUID，不解包旧邮箱元组 |
| 日报未更新 | 调度开关、时间闸门、fin_day_report/预算/分类选稿日志；个人订阅不控制公共抓取 |
| 搜索 500 | 查上游实际日志和额度；保留预算与冷却，不通过反复抓取或重启试错 |
| 普通对话断流 | 查原 run_id、任务状态与结果同步；不换请求编号重发或重复扣分 |
| 计费结果未知 | 按原业务 ref_id、HC 短 requestId 与本地流水核对；不自动退款或删除回执 |

中断模板订单必须先核对请求指纹、清单、HTML/PNG 和 OBS。恢复 CLI 要显式 `--user-id <本站UUID>`，默认预演；成功补记可能触发扣费，需保持全部生成写入停止。历史 `--refund-missing` 名称不代表平台退款，详见 [部署细节](DEPLOYMENT.md#64-中断模板订单恢复)。
