# Jenkins test 分支独立发布

> 当前产品已于 2026-11-10 发布到测试服并切换 fin_daily_agent；操作入口见 [运维手册](../OPERATIONS.md)，具体版本及验收见 [发布记录](../../docs/RELEASE_20261110.md)。本次实际通过受控 SSH 复用以下服务器构建规则执行，并未触发 Jenkins UI 任务。本文后面的 2026-11-04 验证与资源观测是历史记录。

两个 Freestyle 任务的 Git「Branches to build」都设置为 `*/test`，分别关联
news-report-agent-web 和 agent 仓库，并关闭各任务自己的并发构建。先将要发布的修复合入各自
test 分支；任务只发布该分支实际检出的提交，不会自动合并 master 或其他分支。

将 [web-test.sh](web-test.sh) **完整内容**复制到 web 任务的 Execute shell；
将 [agent-test.sh](agent-test.sh) **完整内容**复制到 agent 任务。web 任务无需检出 agent。
保留脚本的第一行 Bash shebang，不使用 Jenkins 默认的 `sh -xe`。
不需要再串联触发另一个任务。

## 部署前提

- Jenkins 节点安装 Git、Bash、OpenSSH，已配置到测试服 `hcadmin` 的 SSH 凭据。
  `accept-new` 需要 OpenSSH 7.6+；旧版本应预先维护 known_hosts 并改成 `yes`。
- 服务器安装 Docker + Compose v2、Bash、curl、flock、timeout。
  hcadmin 须能操作 Docker，并读取现有部署目录的配置文件。
- 复用服务器 `/opt/web/fin-daily/docker-compose.yml`、`.env`、`backend/.env`、
  `config.yaml` 和持久目录；这是一套已初始化的部署，脚本不负责首次安装数据库和账户。
- Compose 项目名为 `fin-daily`，服务名为 `web` / `backend`，镜像分别为
  `fin-daily-web:latest` / `fin-daily-backend:latest`。如服务器已改名，先同步修改脚本。
- 服务器 `.env` 保留前端现有的 `VITE_ADMIN_USERNAME`、`VITE_ADMIN_PASSWORD`、
  `VITE_API_USERNAME`、`VITE_API_PASSWORD`。这些值通过 BuildKit secret 只在服务器构建时读取，
  不要写入 Jenkins 命令或 Git。当前测试登录机制会将 VITE 登录参数编译进 JS。

可选 Jenkins 参数：`IP`（默认 `<your-server-ip>`）、`WEB_USER`（默认 `hcadmin`）、
`DEPLOY_DIR`（默认 `/opt/web/fin-daily`）、`COMPOSE_PROJECT`（默认 `fin-daily`）、
`DOCKER_MIRROR`（默认 `docker.m.daocloud.io`）；web 另有
`VITE_BASE_PATH`（默认 `/daily-report/`）。脚本中的路径校验限定部署目录在 `/opt/` 内。

## 行为与保护

- 通过 `git archive HEAD` 上传已检出的提交，使用独立 release 目录；不将工作区
  未跟踪的环境文件、dist、虚拟环境或数据同步到服务器，不使用 `rsync --delete`。
- 两任务共用服务器 `.jenkins-deploy.lock`，构建和切换串行，防止同时改镜像标签。
- web 只构建 web 镜像，执行 `up --no-deps --no-build --pull never web`。
  agent 只构建 backend，执行相同的 backend 定向更新。两者都不执行全量 `up --build`。
- backend 更新后 nginx 需要重新解析新的上游 IP，只执行 nginx reload，**不打包或重建 web**。
- 构建成功后才切换镜像。保留旧镜像 before 标签；更新或检查失败时恢复旧镜像。
  启动失败日志仅写入服务器 release 目录的 failure.log，不把全部配置或日志直接输出到 Jenkins。
  不迁移或清空业务库，不覆盖持久配置和数据目录。
- 镜像带 Git revision 标签，发布后验证实际容器版本；web 检查 HTML 引用的 JS
  确实返回 JavaScript，backend 等待 healthy 并检查 `/docs`。
  这些是部署冒烟，不代替真实用户登录、计费、搜索和分享业务验收。
- release 目录、旧镜像和构建缓存不会自动删除，按运维保留策略另行清理。

## 国内源

| 依赖 | 脚本使用的地址 |
| --- | --- |
| Docker Hub | `docker.m.daocloud.io/library/node:22-alpine`、`docker.m.daocloud.io/library/nginx:1.27-alpine`、`docker.m.daocloud.io/library/python:3.12-slim-bookworm` |
| npm | `https://registry.npmmirror.com` |
| Python / uv | `https://mirrors.huaweicloud.com/repository/pypi/simple` |
| Debian APT | `mirrors.huaweicloud.com/debian`、`mirrors.huaweicloud.com/debian-security` |

镜像引用方式依据 [DaoCloud 官方文档](https://github.com/DaoCloud/public-image-mirror)。
它还提供 GHCR 的 `ghcr.m.daocloud.io` 前缀，但本脚本直接通过国内 PyPI 安装固定版本
`uv==0.11.1`，避免后端 Dockerfile 的 `COPY --from=ghcr.io/...` 隐藏外网访问。
脚本优先复用已缓存的基础镜像；缺少镜像时才拉取上述国内前缀。
公开镜像站的白名单和网络策略会变化，以上不是对测试服连通性的保证；
未执行测试服拉取验证。建议稳定后将所需版本缓存到公司内部 Harbor。

当前检出版本的 backend/uv.lock 中 registry 和所有 2687 个包文件 URL 均指向华为云。
索引必须与该锁文件一致：脚本使用 `UV_INDEX_URL` 指定华为云并保留 `uv sync --locked`。
已离线验证同源 `uv export --locked --no-dev --no-emit-workspace` 可以读取当前锁文件。
这不是后端完整镜像构建验证；test 分支若采用不同索引，应先统一配置、重新生成并提交锁文件，
不要在 Jenkins 中把 `--locked` 直接替换成 `--frozen`。
参见 [uv 锁文件说明](https://docs.astral.sh/uv/concepts/projects/sync/)。

两份脚本已完成外层及远程 Bash 语法检查，并通过六个模拟场景：web/backend 的成功发布、
构建失败不切换、启动失败回滚；同时检查只更新目标服务、持久配置不变。
这些验证不连接真实 Docker 或 SSH。未在 Jenkins 保存配置或触发任务，也未切换测试服容器。


## 2026-11-04 缓存与分支校验加强

- 同时校验 Jenkins 的 branchs/BRANCH_NAME/GIT_BRANCH/GIT_LOCAL_BRANCH、实际附着分支、
  HEAD/origin/test 和可选 GIT_COMMIT。明确选择 master 时，即使 SHA 与 test 相同也会在上传前拒绝。
  标准 Jenkins detached HEAD 是允许的，但必须有明确的 test 分支上下文。
  这是 CI 发布入口约束，不会撤销服务器管理员手工操作 Docker 的权限。
- 基础镜像已缓存时不重新 pull，保留 `--pull=false`。后端增加以提交、生成 Dockerfile、
  Python 基础镜像 ID 为键的整镜像缓存，相同输入可跳过构建。
- 后端第三方依赖只依赖 pyproject.toml、uv.lock 及三个工作区清单，使用
  `--no-install-workspace --no-dev` 安装；运行阶段直接 `FROM dependencies` 继承依赖层，
  不跨阶段 COPY 整份 .venv。后续再复制业务源码并安装工作区，业务代码变更不使第三方依赖层失效。
- 两次 uv 安装使用同一 BuildKit cache，系统包/uv 安装层继续保留；不在每次任务后清理构建缓存。
  首次使用新 Dockerfile 或更换基础镜像/锁文件仍需完整构建，不能保证立刻降到几秒。
- 服务重建后加载服务器最新环境和配置；不重建前端。web 仅让最后的编译步骤按构建编号执行，
  npm 依赖层仍可复用，防止 BuildKit secret 变化却继续使用旧编译结果。
- 来源配置新增 `GATEWAY_CORS_ORIGINS`，只接受协议、域名、端口。分享 URL 保留 `/daily-report`
  路径，而登录来源不能包含它。更新环境后需要重新创建 backend，单纯 restart 不更新容器环境。

本地验证：两个脚本各 8 个分支门禁场景、7 个发布/回滚/缓存模拟场景及双层 Bash 语法检查。
依赖清单单独复制后也已通过本地离线锁文件导出验证。
这些结果不等于新缓存布局已在 Jenkins 完整构建或完成计时测试。

测试服补充验证：实际 uv 0.11.1 在禁网容器中，使用仅含 4 份 pyproject.toml 与 uv.lock 的目录完成 `uv export --offline --locked --no-dev --no-emit-workspace`，确认依赖层无需提前复制业务源码。该条在 2026-11-04 时尚未完整构建；2026-11-10 已按相同规则完成服务器构建，后端约 39 秒，不代表任意依赖变更后的构建耗时。

## COPY 卡顿与宿主机资源争抢（2026-11-04）

测试服曾在构建时出现 25～31 的负载、47%～58% I/O wait 和 Chrome OOM。
已按 Docker upperdir 确认，prism-crawler 对应的宿主机 fuse-overlayfs 进程占约 3.6GB RSS；
这部分占用不能只靠 `docker stats` 中的容器内存判断。磁盘剩余空间正常不代表 I/O 没有瓶颈。
这些观测说明资源争抢明显，尚不足以断言 FUSE 内存泄漏或定位全部 OOM 进程所属容器。

后端脚本改为直接继承依赖阶段，避免大体积 venv 的跨阶段 COPY；Chromium、字体与 uv
只安装一次，编译工具在安装第三方依赖的同一个 RUN 中安装并移除。保留原有分支门禁、
镜像缓存键和回滚流程，并打印构建开始时间、提交及成功构建耗时。
首次切换此布局仍会重建依赖层；尚无新布局在测试服的完整构建计时，不能承诺恢复到 90 秒。

应用方式：将更新后的 agent-test.sh **完整替换** Jenkins Execute shell，检出最新 test 提交再构建。
仅更新 Git 文件不会更新已粘贴到 Jenkins 的脚本。发布后核对 release.txt 与容器 revision，
避免把旧提交的成功构建当成最新版本。

资源治理建议：优先将构建移到独立 Jenkins 构建节点或错开爬虫高峰；同机时先评估爬虫并发和
宿主机 FUSE 占用。容器内存限制未必覆盖宿主机 FUSE 进程。增加内存或适量 swap 可作为
OOM 缓冲，但不能解决磁盘吞吐瓶颈。更换 Docker 存储驱动需要备份和维护窗口，不能直接在线切换。
排障不要自动 prune 缓存、重启 Docker 或停止其他业务服务。
