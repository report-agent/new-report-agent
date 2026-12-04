# 部署文档 · 财经日报 AI 智能体

> 当前日常入口为 [运维手册](OPERATIONS.md)，2026-11-10 已完成测试服新库切换，见 [实际发布记录](../docs/RELEASE_20261110.md)。下文保留首次安装与历史 UI 升级细节；现有 Jenkins 发布优先使用组件独立脚本，不按旧章节执行全量构建。

适用环境：CentOS 7+ / Docker 20.10+（测试服实测 Docker 26.1.4 + Compose v2）。
可使用已准备的离线镜像包部署；服务器在线构建会访问配置的依赖镜像源，应用运行也需要模型及搜索出站能力。

## 1. 架构总览

```
浏览器
  │  http://<服务器>:8080
  ▼
fin-daily-web (nginx: 静态页面 + /api 反代，SSE 关缓冲长超时)
  │  http://backend:8001
  ▼
fin-daily-backend (FastAPI / deer-flow LangGraph)
  ├─ DeepSeek API（对话模型，需出站到 api.deepseek.com）
  ├─ Prism 搜索（内网端点，生产/测试两套 token）
  └─ Chromium（容器内置，分享页截图）
```

| 容器 | 镜像 | 端口 | 说明 |
| --- | --- | --- | --- |
| web | `fin-daily-web:latest` | 宿主 `8080` → 80 | Vue3 前端 dist + nginx |
| backend | `fin-daily-backend:latest` | 容器内 8001（不对外暴露） | python:3.12-slim + Chromium + 中文字体 |

框架文件和分享产物以**目录挂载**形式持久化；当前财经业务数据独立存储在 MySQL：

| 宿主路径（相对部署目录） | 容器路径 | 内容 |
| --- | --- | --- |
| `backend/.deer-flow/` | `/app/backend/.deer-flow` | 框架运行库、模型 checkpoint、长期记忆、技能视图及分享产物 |
| `backend/data/` | `/app/backend/data` | 遗留 SQLite/订阅 JSON 与迁移备份；业务数据已统一到 MySQL |
| `config.yaml` | `/app/config.yaml`（只读） | 模型注册等业务配置 |

## 2. 服务器要求

- 磁盘 ≥ 10 GB 可用（两镜像解压后约 2 GB，日志与数据另计）
- 内存 ≥ 4 GB（Chromium 截图峰值约 500 MB）
- 出站连通性：
  - `api.deepseek.com:443`（对话模型）
  - Prism 搜索端点（生产 `prism-search.internal.example.com` 或测试 `<prism-search-host>:8081`）
- Docker 服务已 `systemctl enable docker`（开机自启）
- 建议配置 Docker 日志轮转（`/etc/docker/daemon.json`）：
  ```json
  { "log-driver": "json-file", "log-opts": { "max-size": "50m", "max-file": "3" } }
  ```

## 3. 首次部署

### 3.1 本地构建镜像

在**后端仓库根目录**执行（构建机会用到代理拉基础镜像）：

```bash
# 后端镜像（多阶段：uv 锁定依赖 + chromium + fonts-noto-cjk）
docker build -f Dockerfile.backend -t fin-daily-backend:latest .

# 前端镜像（构建期打入自动登录账号，见 3.2 准备 .env）
docker build -t fin-daily-web:latest ../news-report-agent-web \
  --build-arg VITE_ADMIN_USERNAME=admin \
  --build-arg VITE_ADMIN_PASSWORD=<管理员密码>
```

> 前端管理员密码是**构建期**打进 JS 的，改密码必须重建 web 镜像
> （或先用后端 reset_admin 重置后重建）。接正式用户体系后该机制移除。

### 3.2 准备部署包

部署目录（下文称 `$DEPLOY`）需要这些文件：

```
fin-daily/
├── docker-compose.yml        # 仓库根目录
├── config.yaml               # 仓库根目录（模型注册等）
├── .env                      # compose 变量，见下
├── backend/.env              # DeepSeek key / Prism token（勿入库）
├── backend/.deer-flow/       # 运行、检查点、JWT 密钥、记忆和产物
└── backend/data/             # 遗留数据/迁移备份（首次部署不需要 articles.db）
```

`.env`（与 docker-compose.yml 同级）至少配置以下字段：

```dotenv
SHARE_BASE_URL=http://<服务器IP或域名>:8080   # 分享链接对外前缀，可包含 /daily-report
GATEWAY_CORS_ORIGINS=http://<服务器IP或域名>:8080 # 浏览器来源，不含路径
VITE_ADMIN_USERNAME=admin
VITE_ADMIN_PASSWORD=<管理员密码>              # 与构建 web 镜像时一致
WEB_PORT=8080
```

财经业务库须在 `backend/.env` 明确设置 `BUSINESS_DB_BACKEND=mysql`，并配置
`DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME`（或匹配的 `BUSINESS_DB_URL`）。
产品还应配置 `GATEWAY_USER_REPOSITORY=prism_ext.user_repository:MySQLUserRepository`，DB_NAME 固定 fin_daily_agent；框架 `config.yaml database.backend` 保持原值。
已有 SQLite 安装先按 [MySQL 迁移步骤](MYSQL_MIGRATION.md) 完成备份与数据迁移，再启动新版后端。
显式 SQLite 保留给业务适配器 fixture；当前产品账户仓储要求 MySQL，新库不自动回退旧邮箱库。
本地与测试服保持 `DAILY_REPORT_SCHEDULER_ENABLED=false`。其他环境如需开启，单独核对共享调度与场次命名锁；发布脚本不顺带打开。

> `SHARE_BASE_URL` 用于分享页公网前缀，可以包含子路径；`GATEWAY_CORS_ORIGINS`
> 单独填写浏览器来源（协议 + 域名 + 端口），多个来源用逗号分隔，不包含 `/daily-report`。
> 将带路径的分享地址用作来源会导致登录被跨站校验拦截。

打包镜像与配置：

```bash
docker save fin-daily-backend:latest fin-daily-web:latest | gzip > fin-daily-images.tar.gz
tar -czf fin-daily-bundle.tar.gz docker-compose.yml config.yaml .env backend/
```

### 3.3 传输到服务器（内网无法 pull 镜像时）

大文件建议分卷传输（单卷 < 100 MB，便于重传）：

```bash
split -b 96m fin-daily-images.tar.gz images.part   # 或用 deploy/split.py
scp images.part* user@<服务器>:~/parts/
```

> **Windows Git Bash 踩坑警告**：调用 python/node 脚本传 POSIX 路径参数时，
> MSYS 会把 `/home/...` 自动改写成 `C:/.../git/home/...`，导致文件落到错误目录。
> 执行前必须 `export MSYS2_ARG_CONV_EXCL="*"`，或改用 scp/绝对 Windows 路径。

### 3.4 服务器侧启动

```bash
mkdir -p ~/fin-daily && tar -xzf fin-daily-bundle.tar.gz -C ~/fin-daily
cat ~/parts/images.part* > fin-daily-images.tar.gz
docker load -i fin-daily-images.tar.gz
cd ~/fin-daily && docker compose up -d
docker compose ps    # backend 应显示 healthy
```

验证：

```bash
curl -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/                    # 200
curl -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/credits/balance # 401 未登录即链路通
```

服务启动后只处理启动之后到达生成时间的场次；启动前已经错过的场次不自动补跑，需要时通过既有手工入口处理。

## 4. 监控与自愈（三层）

1. **容器级**：compose 中 `restart: unless-stopped`，崩溃自动拉起；
   backend 自带 healthcheck（30s 探测 `/docs`）。
2. **主机级**：`systemctl enable docker`，服务器重启后容器自动恢复。
3. **应用级**：用户 crontab 每 5 分钟探活，失败自动重建：

   ```cron
   */5 * * * * curl -sf -o /dev/null http://127.0.0.1:8080/ || (cd /home/<用户>/fin-daily && /usr/bin/docker compose up -d) >> /home/<用户>/fin-daily/healthcheck.log 2>&1
   ```

日常查看：

```bash
docker compose ps                              # 状态
docker compose logs -f backend                 # 后端日志（含调度器）
docker compose logs backend | grep 日报        # 日报调度记录
```

## 5. 日报调度时刻表

| 场次 | 数据时间窗 | 拉取 | 推送 |
| --- | --- | --- | --- |
| 早报 | 前一日 18:00 ~ 当日 07:35 | 07:40 | 08:00 |
| 午报 | 当日 08:00 ~ 11:35 | 11:40 | 12:00 |
| 晚报 | 当日 12:00 ~ 17:35 | 17:40 | 18:00 |

调度器以后端容器系统时间为准，只处理启动后到达拉取时间的场次；启动前已经错过的场次不自动补跑。
生成后资讯按四分类（宏观/银行/基金/证券）同步入库，首页展示。

## 6. 升级与维护

### 6.1 升级（改代码后）

```bash
# 本地：重建镜像 → save → 传分卷 → 服务器 load
ssh user@<服务器>
cd ~/fin-daily
docker load -i ~/fin-daily-images.tar.gz
docker compose up -d        # 镜像变了会自动重建容器，数据卷不受影响
```

只改挂载的 `config.yaml`：修改后 `docker compose restart backend`。
修改 `backend/.env` 或 Compose 环境变量后，执行 `docker compose up -d --no-build backend`
重新创建容器以加载新环境；仅 restart 不会更新容器环境变量。代码/依赖改动仍须重建镜像。
纯文档更新无需重新打包或部署。

通用存储包抽离版本需重建 **backend** 镜像（已有 `COPY backend` 会包含新工作区包），
并通过 `uv sync --locked` 安装 `deerflow-storage-adapters[mysql]`。仅复制 `prism_ext/` 会缺少依赖。
本次抽离保留配置及数据格式，无需再次导入旧 SQLite；未涉及前端变更时不必重建 web。

### 6.1.1 本次 UI 与分享页升级（2026-10-29）

本次需要**同时重建 web 和 backend 两个镜像**。web 包含新首页、对话样式、字体与八款
模板缩略图；backend 包含动态分享版式、二维码及 Playwright/Pillow 截图依赖。
仅重启旧容器、仅上传前端 `dist/`，都不足以更新完整功能。

服务器可以访问代码仓库和构建依赖时，在现有 `agent` 仓库目录执行：

```bash
git pull --ff-only
git -C ../news-report-agent-web pull --ff-only
docker compose up -d --build backend web
docker compose ps
```

服务器离线时，在可构建镜像的机器拉取两个仓库，按 3.1 节重建两个镜像（前端继续使用
现有管理员账号构建参数），再重新导出镜像包：

```bash
docker save fin-daily-backend:latest fin-daily-web:latest | gzip > fin-daily-images.tar.gz
```

将新镜像包传到服务器，按本节 `docker load` / `docker compose up -d` 更新。
保留现有 `.env`、`backend/.env` 和数据挂载目录；无需重新初始化账号或数据库。
本地开发预览 `npm run dev` 会自动更新；普通静态托管则执行 `npm ci && npm run build`，
发布完整 `dist/`，后端另行同步依赖并重启。本次操作不需要重新打包 App 原生壳，前提是
App 加载的是服务器上的 H5；如果 H5 离线内置在安装包中，则需按 App 的资源发布流程更新。

升级后验收：

- 刷新 H5，确认蓝白淡紫首页、横向订阅/分享入口、领域图标以及无底部导航。
- 检查三场日报与分类资讯仍展示真实数据，菜单可进入订阅和分享记录。
- 生成分享页，确认八款版式可选，切换模板沿用原稿，HTML 和 PNG 均可打开。
- 解码长图底部二维码，确认地址等于该分享页 URL；手机扫码需要 `SHARE_BASE_URL`
  使用手机可访问的服务器地址，不能使用 `127.0.0.1`、容器名或容器内部端口。
- 较长日报应包含最后一条资讯、来源和二维码；新模板只用于新生成/重新生成的分享页，
  已有分享链接对应的历史 HTML/PNG 保持原样。

后端使用镜像内已安装的 Chromium，无需执行 `playwright install` 下载额外浏览器。

### 6.1.2 记录、日报分享与模板计费补充更新

本次补充更新同样需要重建前后端镜像。后端新增 `esdk-obs-python` 依赖，业务库首次启动
自动在所选业务库创建会话历史及模板生成订单表。当前 MySQL 部署的历史和积分账本由
MySQL 持久化，`backend/data/` 挂载仅保留遗留数据与迁移备份，不能替代业务库备份。
无需执行数据库清空或管理员初始化操作。

在服务器的 `backend/.env` 配置 `OBS_ENABLED=true`、`OBS_ENDPOINT`、`OBS_AK`、`OBS_SK`、
`OBS_BUCKET`、`OBS_PUBLIC_BASE_URL`，可选 `OBS_SHARE_PREFIX`（默认 `financial-daily/share`）。
字段参考 `backend/.env.example`；凭证通过现有配置交付渠道设置，不放入 Git 或前端构建参数。
上传服务地址和图片公开访问地址分别配置；App H5 使用 HTTPS 时，公开图片地址也应支持 HTTPS。
本地开发已参考指定项目开发环境配置，服务器仍应使用其对应环境的 OBS 凭证与域名。

配置完成后重建 `backend` 与 `web`，生成一份免费模板分享图并检查其 `image_url` 是 OBS/CDN
地址且能打开；开启收费模板会确认本次 5 积分，生成失败不预扣模板积分。重新打开同一结果、复制链接、
保存已有图片不重复收费；再次使用收费模板重新生成单独计费。
历史会话默认取最近 10 轮，向上滚动加载更早记录；此前未启用展示历史存储的旧轮次不自动回填。

### 6.2 重置管理员密码

```bash
docker compose exec backend sh -c "cd backend && uv run --no-sync python -m app.gateway.auth.reset_admin"
# 新密码写入 backend/.deer-flow/admin_initial_credentials.txt
# 注意：前端自动登录密码是构建期打死的，重置后需用新密码重建 web 镜像
```

### 6.3 备份

当前 MySQL 部署需分别备份：

- MySQL 业务库的一致性备份，包含资讯、日报、积分流水、会话展示历史、模板订单和订阅。
- `backend/.deer-flow/`（原生运行/checkpoint、JWT 密钥、记忆和本地分享 HTML/PNG）与
  `backend/data/`（遗留数据及迁移备份）；文件型数据库须停写或使用其一致性备份机制。
- 受限保存的环境配置，以及 OBS 分享对象（按对象存储的备份/保留策略维护）。

显式 SQLite 部署也须一致性备份对应业务数据库；切换适配器不会自动迁移数据。
备份保留在服务器受限目录。恢复时核对切换后新增记录，不能用过时 SQLite 覆盖当前 MySQL 账本。
迁移和测试服切换记录见 [MySQL 迁移手册](MYSQL_MIGRATION.md)。

### 6.4 中断模板订单恢复

本版本需重建 backend 镜像。连接池及超时配置见 `backend/.env.example`；环境变量改动需
重新创建容器，不能仅 restart。业务表结构不变，不需要重新导入旧 SQLite。

发生进程崩溃后，先备份账本并停止所有共用业务库的生成进程（包括开发机、其他后端实例），
保持停写直到恢复结束。只停止调度开关不足以停止用户发起的生成。
工具必须显式指定 `--user-id <fin_user.id UUID>`，不再使用 CREDITS_USER_EMAIL 或默认管理员兜底。预演指定用户的 pending 模板订单：

```bash
docker compose stop backend
# 默认预演，不修改订单或账本；不会自动建表或运行调度器
docker compose run --rm --no-deps backend sh -c 'cd backend && uv run --no-sync python -m scripts.recover_template_orders --share-dir .deer-flow/share --user-id <本站用户UUID>'
# 核对预演后，补记有完整且指纹一致产物的成功订单
docker compose run --rm --no-deps backend sh -c 'cd backend && uv run --no-sync python -m scripts.recover_template_orders --share-dir .deer-flow/share --user-id <本站用户UUID> --apply --workers-stopped'
```

有完整结果清单且请求指纹、HTML/PNG 一致的订单可补记成功；无结果、指纹不符、重复或损坏
清单默认留待人工核对。`--workers-stopped` 是运维确认，不是分布式锁。
确实缺少产物且已核对 OBS/备份后，才显式加 `--refund-missing`（同样先预演、再 apply）。
存在损坏清单时保留待核对。平台无退款接口，历史 --refund-missing 仅是旧本地状态名，不代表平台退分；补记成功可能扣费，应先核对现有流水。此工具不按订单超时自动处理，
也不自动处理普通对话积分、历史用户或未被当前 share 目录覆盖的其他实例产物。
所有订单核对完成后再恢复 `docker compose up -d backend`，保留预演及执行输出供审计。

## 7. 故障排查

### 日报搜索额度保护

此修复需要重建 backend 镜像。`fin_day_report` 直接以日期、场次、文章类型为主键，统一保存
场次状态、生成预算与搜索检查点；不读取或迁移 `fin_report_generation_budget`。
旧结构须先完成表改造，启动过程不做历史数据兼容。
`DAILY_REPORT_MAX_ATTEMPTS=2`、`DAILY_REPORT_RETRY_SECONDS=600` 控制每场每天的持久尝试预算，
手动、对话工具和调度共用。主检索关键词由 `fin_report_config.report_queries_*` 配置，默认每天
13 次，实际次数按表内数组计算；默认配置下最坏每场查询各重复一次，总上限 26 次主检索请求。
上游持续报错时每次生成只发第一个失败请求，随后停止，并进入 600 秒进程内冷却；重启不会清空
每日预算。此计数是搜索 API 请求，不等于底层代理 IP 或引擎请求数。

旧结构不自动迁移；表改造后的场次以 `fin_day_report.attempts` 和冷却时间控制重试，不补跑历史失败请求。
生成入口持有当前场次的 MySQL 命名锁后，才会回收遗留的 active/generating 状态并续跑，仍受尝试预算限制。
不要通过重启、force、删除 `fin_day_report` 行或重置 attempts 制造无限重试。`force` 只影响获取时间闸门。

搜索地址和 Token 必须明确通过环境注入，缺失时不联网。2026-11-02 本次 HTTP 500 的原因
已由负责人确认：搜索服务的代理额度耗尽。日报旧版每 10 分钟整轮重试，造成额外无效请求；
本次修复负责预算止损与结果复用，不会补充代理额度，也不会把错误响应标为成功日报。

恢复时先在搜索/代理服务侧处理额度及出网能力，再通过服务状态、供应商额度和日志确认恢复；
确需实际请求时仅做受控单次验证，不循环搜索。保留现有预算和 600 秒冷却，不重启清零。
失败场次的手动入口与 force 同样受 attempts 和冷却限制；确需补发时先核对进程、产物和
场次记录，由运维明确安排受控恢复，不批量清表或重放。新日期按正常预算自动执行。
其他 HTTP 500 仍需按当时的服务日志定位，不能把状态码本身当作代理额度耗尽的证据。
回滚至旧镜像时保持 `DAILY_REPORT_SCHEDULER_ENABLED=false`，避免恢复旧版无限失败重试。

| 现象 | 排查 |
| --- | --- |
| 搜索持续 HTTP 500 | 本次事故确认为代理额度耗尽；检查搜索服务日志、代理服务状态与供应商额度，保留熔断及日报预算，避免循环重试 |
| 调度器提示"距下场还有 N 小时"且与实际不符 | 容器默认 UTC：compose backend 需设 `TZ: Asia/Shanghai`（已内置），改后 `docker compose up -d backend` 重建 |
| 某场次一直不生成 | 查 `fin_day_report` 的 status/error/attempts/active，并核对 `fin_report_config` 关键词；场次生成不受用户订阅门控 |
| 登录 403 / CSRF 报错 | 浏览器地址与 `.env` 的 `SHARE_BASE_URL` 不一致（CORS 白名单来源） |
| 某场次一直不生成 | 检查调度开关、时间闸门、fin_day_report、持久预算与分类选稿日志；个人订阅不控制公共采集 |
| 登录 403 / CSRF 报错 | 核对 GATEWAY_CORS_ORIGINS 的纯 origin、代理转发及会话/CSRF；SHARE_BASE_URL 只负责分享前缀 |
| 分享链接别人打不开 | `SHARE_BASE_URL` 填了 localhost，改成服务器可达地址后重启 backend |
| 对话卡住无流式输出 | nginx 反代需关缓冲（镜像内已配 `X-Accel-Buffering: no` 与长超时）；查 `docker compose logs web` |
| 截图中文乱码/方块 | 后端镜像需含 `fonts-noto-cjk`（已内置），勿用精简镜像覆盖 |
| 截图超时/Chromium 崩溃 | 容器内必须 `--no-sandbox`（已打补丁）；内存不足时先查 `dmesg` |
| 首页分类无内容 | 未到场次时间窗；或看调度日志 `docker compose logs backend \| grep 日报` |
| 磁盘告警 | `docker system df`，旧镜像 `docker image prune`；日志轮转见 §2 |

## 8. 安全说明

- `backend/.env` 含 DeepSeek key 与 Prism token，**严禁提交进 git**（仓库 .gitignore 已覆盖）。
- 前端 JS 内含自动登录用的管理员密码（单管理员测试环境设计），该兼容方式只适用于受控开发/测试；平台用户走授权，不应在对外构建放置特权管理员凭据。
- 后端 8001 端口不直接暴露宿主，全部流量经 web 容器的 nginx 反代。
- 传输脚本中不要硬编码服务器密码；`deploy/` 下含密钥的产物已在 .gitignore 屏蔽。
