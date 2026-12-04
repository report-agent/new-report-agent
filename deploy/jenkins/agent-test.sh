#!/usr/bin/env bash
# Jenkins Execute shell：完整复制本文件；SCM 分支设为 */test。
set -Eeuo pipefail
set +x

SRC=${WORKSPACE:?Jenkins WORKSPACE 未设置}
IP=${IP:-<your-server-ip>}
WEB_USER=${WEB_USER:-hcadmin}
DEPLOY_DIR=${DEPLOY_DIR:-/opt/web/fin-daily}
PROJECT=${COMPOSE_PROJECT:-fin-daily}
HUB=${DOCKER_MIRROR:-docker.m.daocloud.io}

# 必须明确选择 test；即使 master 与 test 暂时指向相同 SHA，也不放行 master。
DECLARED=0
for key in branchs BRANCH_NAME GIT_BRANCH GIT_LOCAL_BRANCH; do
  value=${!key:-}
  [[ -z "$value" ]] && continue
  case "$value" in
    test|origin/test|refs/heads/test|refs/remotes/origin/test) DECLARED=1 ;;
    *) echo "拒绝发布：$key 选择了非 test 分支：$value"; exit 1 ;;
  esac
done
[[ "$DECLARED" == 1 ]] || { echo '拒绝发布：缺少明确的 Jenkins test 分支上下文'; exit 1; }
ACTUAL_BRANCH=$(git -C "$SRC" symbolic-ref --quiet --short HEAD 2>/dev/null || true)
[[ -z "$ACTUAL_BRANCH" || "$ACTUAL_BRANCH" == test ]] || { echo "拒绝发布：工作区实际分支为 $ACTUAL_BRANCH"; exit 1; }
REV=$(git -C "$SRC" rev-parse HEAD)
TEST_REV=$(git -C "$SRC" rev-parse refs/remotes/origin/test)
[[ "$REV" == "$TEST_REV" ]] || { echo '拒绝发布：HEAD 与 origin/test 不一致'; exit 1; }
[[ -z "${GIT_COMMIT:-}" || "$GIT_COMMIT" == "$REV" ]] || { echo '拒绝发布：GIT_COMMIT 与工作区不一致'; exit 1; }
[[ "$IP" =~ ^[a-zA-Z0-9._-]+$ && "$WEB_USER" =~ ^[a-zA-Z0-9_-]+$ ]]
[[ "$DEPLOY_DIR" =~ ^/opt/[a-zA-Z0-9_./-]+$ && "$DEPLOY_DIR" != *..* ]]
[[ "$PROJECT" =~ ^[a-zA-Z0-9_-]+$ && "$HUB" =~ ^[a-zA-Z0-9._:/-]+$ ]]
TAG="test-${REV:0:12}-$(date +%Y%m%d%H%M%S)"
RELEASE="$DEPLOY_DIR/releases/backend/$TAG"
SSH=(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new "$WEB_USER@$IP")

"${SSH[@]}" "umask 077; mkdir -p '$RELEASE/src'"
git -C "$SRC" archive --format=tar "$REV" |
  "${SSH[@]}" "tar --no-same-owner -xf - -C '$RELEASE/src'"

"${SSH[@]}" "bash -s -- '$DEPLOY_DIR' '$PROJECT' '$RELEASE' '$TAG' '$REV' '$HUB'" <<'REMOTE'
set -Eeuo pipefail
set +x
umask 077
DEPLOY=$1 PROJECT=$2 RELEASE=$3 TAG=$4 REV=$5 HUB=$6
test -r "$DEPLOY/.env"
test -r "$DEPLOY/backend/.env"
test -r "$DEPLOY/config.yaml"
test -r "$DEPLOY/docker-compose.yml"
exec 9>"$DEPLOY/.jenkins-deploy.lock"
flock -w 1800 9
export DOCKER_BUILDKIT=1
compose() { docker compose --project-directory "$DEPLOY" --env-file "$DEPLOY/.env" -p "$PROJECT" -f "$DEPLOY/docker-compose.yml" "$@"; }
PYTHON_IMAGE="$HUB/library/python:3.12-slim-bookworm"
if ! docker image inspect "$PYTHON_IMAGE" >/dev/null 2>&1; then
  if docker image inspect python:3.12-slim-bookworm >/dev/null 2>&1; then
    docker tag python:3.12-slim-bookworm "$PYTHON_IMAGE"
  else
    timeout 240 docker pull "$PYTHON_IMAGE"
  fi
fi

# 固定 uv 版本走国内 PyPI，彻底去掉 ghcr.io COPY；依赖仍使用 --locked。
# Huawei 与当前 uv.lock 的 registry/包文件地址一致，不能临时换成另一个 index。
cat >"$RELEASE/Dockerfile.backend" <<'DOCKERFILE'
ARG PYTHON_IMAGE
FROM ${PYTHON_IMAGE} AS dependencies
ARG APT_MIRROR=mirrors.huaweicloud.com
ARG UV_INDEX_URL=https://mirrors.huaweicloud.com/repository/pypi/simple
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy PIP_DISABLE_PIP_VERSION_CHECK=1
RUN sed -i -e "s|deb.debian.org|${APT_MIRROR}|g" -e "s|security.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends chromium fonts-noto-cjk curl ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir --index-url "$UV_INDEX_URL" uv==0.11.1
WORKDIR /app
# 仅清单变化才重建第三方依赖层；业务代码不进入这一阶段。
COPY backend/pyproject.toml backend/uv.lock ./backend/
COPY backend/packages/harness/pyproject.toml ./backend/packages/harness/
COPY backend/packages/extension-api/pyproject.toml ./backend/packages/extension-api/
COPY backend/packages/storage-adapters/pyproject.toml ./backend/packages/storage-adapters/
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    apt-get update \
 && apt-get install -y --no-install-recommends build-essential git \
 && cd backend && uv sync --locked --no-dev --no-install-workspace \
 && apt-get purge -y --auto-remove build-essential git \
 && rm -rf /var/lib/apt/lists/*

# 直接继承依赖层；避免 fuse-overlayfs 上跨阶段复制整份 .venv。
FROM dependencies AS runtime
COPY backend ./backend
COPY skills ./skills
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked \
    cd backend && uv sync --locked --no-dev
ENV LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONIOENCODING=utf-8 UV_PYTHON_DOWNLOADS=never TZ=Asia/Shanghai
EXPOSE 8001
CMD ["sh", "-c", "cd backend && PYTHONPATH=. exec uv run --no-sync uvicorn prism_ext.server:app --host 0.0.0.0 --port 8001"]
DOCKERFILE

# 相同提交 + 相同构建规则 + 相同 Python 基础镜像，直接复用整镜像。
BASE_ID=$(docker image inspect -f '{{.Id}}' "$PYTHON_IMAGE")
[[ "$BASE_ID" == sha256:* ]]
KEY=$( { printf '%s\n%s\n' "$REV" "$BASE_ID"; cat "$RELEASE/Dockerfile.backend"; } | sha256sum | cut -d ' ' -f 1 )
CACHE_IMAGE="fin-daily-backend:cache-${KEY:0:24}"
if docker image inspect "$CACHE_IMAGE" >/dev/null 2>&1; then
  echo '命中相同提交和构建配置的后端镜像，跳过构建'
  docker tag "$CACHE_IMAGE" "fin-daily-backend:$TAG"
else
  BUILD_STARTED=$SECONDS
  printf 'backend 构建开始：%s，revision=%s\n' "$(date -Iseconds)" "$REV"
  docker build --pull=false --progress=plain \
    -f "$RELEASE/Dockerfile.backend" -t "fin-daily-backend:$TAG" \
    --label "org.opencontainers.image.revision=$REV" \
    --label "com.fin-daily.ci-branch=test" \
    --build-arg "PYTHON_IMAGE=$PYTHON_IMAGE" "$RELEASE/src"
  printf 'backend 镜像构建完成，用时 %s 秒\n' "$((SECONDS - BUILD_STARTED))"
  docker tag "fin-daily-backend:$TAG" "$CACHE_IMAGE"
fi

CID=$(compose ps -q backend)
OLD_IMAGE=''
if [[ -n "$CID" ]]; then
  OLD_IMAGE=$(docker inspect -f '{{.Image}}' "$CID")
  docker tag "$OLD_IMAGE" "fin-daily-backend:before-$TAG"
fi
CHANGED=0
reload_web() {
  local web
  web=$(compose ps -q web)
  if [[ -n "$web" ]] && [[ "$(docker inspect -f '{{.State.Running}}' "$web")" == true ]]; then
    # backend IP 可能变化；仅重新解析 nginx 上游，不构建/重建前端。
    docker exec "$web" nginx -s reload
  fi
}
rollback() {
  rc=$?
  trap - ERR
  if [[ "$CHANGED" == 1 ]]; then
    compose logs --no-color --tail 100 backend >"$RELEASE/failure.log" 2>&1 || true
    if [[ -n "$OLD_IMAGE" ]]; then
      docker tag "$OLD_IMAGE" fin-daily-backend:latest
      compose up -d --no-deps --no-build --pull never --force-recreate --timeout 120 backend || true
      reload_web || true
      echo "backend 已回滚；失败日志：$RELEASE/failure.log"
    fi
  fi
  exit "$rc"
}
trap rollback ERR
docker tag "fin-daily-backend:$TAG" fin-daily-backend:latest
CHANGED=1
# 只更新 backend；保持服务器原 .env、config.yaml、数据卷和 api 容器。
compose up -d --no-deps --no-build --pull never --force-recreate --timeout 120 backend
CID=$(compose ps -q backend)
READY=0
for ((n=0; n<60; n++)); do
  STATUS=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$CID")
  if [[ "$STATUS" == healthy ]]; then READY=1; break; fi
  if [[ "$STATUS" == exited || "$STATUS" == dead ]]; then break; fi
  sleep 5
done
[[ "$READY" == 1 ]]
[[ "$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$CID")" == "$REV" ]]
docker exec "$CID" curl -fsS --max-time 10 http://127.0.0.1:8001/docs -o /dev/null
reload_web
printf 'component=backend\nbranch=test\nrevision=%s\nimage=fin-daily-backend:%s\n' "$REV" "$TAG" >"$RELEASE/release.txt"
trap - ERR
echo "backend 部署成功：$REV；没有打包或重建前端"
REMOTE
