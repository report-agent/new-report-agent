#!/usr/bin/env bash
# Jenkins Execute shell：完整复制本文件；SCM 分支设为 */test。
set -Eeuo pipefail
set +x

SRC=${WORKSPACE:?Jenkins WORKSPACE 未设置}
IP=${IP:-<your-server-ip>}
WEB_USER=${WEB_USER:-hcadmin}
DEPLOY_DIR=${DEPLOY_DIR:-/opt/web/fin-daily}
PROJECT=${COMPOSE_PROJECT:-fin-daily}
BASE=${VITE_BASE_PATH:-/daily-report/}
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
[[ "$PROJECT" =~ ^[a-zA-Z0-9_-]+$ ]]
[[ "$BASE" == / || "$BASE" =~ ^/[a-zA-Z0-9_/-]+/$ ]]
[[ "$HUB" =~ ^[a-zA-Z0-9._:/-]+$ ]]
TAG="test-${REV:0:12}-$(date +%Y%m%d%H%M%S)"
RELEASE="$DEPLOY_DIR/releases/web/$TAG"
SSH=(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new "$WEB_USER@$IP")

# 只传 Git 中的当前提交；不上传工作区的 .env、node_modules 或本地 dist。
"${SSH[@]}" "umask 077; mkdir -p '$RELEASE/src'"
git -C "$SRC" archive --format=tar "$REV" |
  "${SSH[@]}" "tar --no-same-owner -xf - -C '$RELEASE/src'"

"${SSH[@]}" "bash -s -- '$DEPLOY_DIR' '$PROJECT' '$RELEASE' '$TAG' '$REV' '$BASE' '$HUB'" <<'REMOTE'
set -Eeuo pipefail
set +x
umask 077
DEPLOY=$1 PROJECT=$2 RELEASE=$3 TAG=$4 REV=$5 BASE=$6 HUB=$7
test -r "$DEPLOY/.env"
test -r "$DEPLOY/docker-compose.yml"
exec 9>"$DEPLOY/.jenkins-deploy.lock"
flock -w 1800 9
export DOCKER_BUILDKIT=1
compose() { docker compose --project-directory "$DEPLOY" --env-file "$DEPLOY/.env" -p "$PROJECT" -f "$DEPLOY/docker-compose.yml" "$@"; }
ensure_image() {
  if docker image inspect "$1" >/dev/null 2>&1; then return; fi
  if docker image inspect "$2" >/dev/null 2>&1; then docker tag "$2" "$1"; return; fi
  timeout 240 docker pull "$1"
}
NODE_IMAGE="$HUB/library/node:22-alpine"
NGINX_IMAGE="$HUB/library/nginx:1.27-alpine"
ensure_image "$NODE_IMAGE" node:22-alpine
ensure_image "$NGINX_IMAGE" nginx:1.27-alpine

# 不修改源码 Dockerfile；凭据由服务器现有 .env 通过 BuildKit secret 提供。
cat >"$RELEASE/Dockerfile.web" <<'DOCKERFILE'
ARG NODE_IMAGE
ARG NGINX_IMAGE
FROM ${NODE_IMAGE} AS build
WORKDIR /app
COPY package.json package-lock.json ./
ARG NPM_REGISTRY=https://registry.npmmirror.com
RUN npm ci --registry="$NPM_REGISTRY" --no-audit --no-fund --fetch-retries=2 --fetch-timeout=30000
COPY . .
ARG VITE_BASE_PATH=/daily-report/
ARG FRONTEND_BUILD_ID
ENV VITE_BASE_PATH=${VITE_BASE_PATH}
RUN --network=none --mount=type=secret,id=frontend_env,target=/app/.env.production.local,required=true \
    test -n "$FRONTEND_BUILD_ID" \
 && node --input-type=module -e 'import {loadEnv} from "vite"; const env=loadEnv("production",process.cwd(),""); const missing=["VITE_ADMIN_PASSWORD","VITE_API_PASSWORD"].filter(k=>!env[k]); if(missing.length) throw new Error("Missing frontend settings: "+missing.join(","));' \
 && npm run build
FROM ${NGINX_IMAGE}
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
DOCKERFILE

docker build --pull=false --progress=plain \
  -f "$RELEASE/Dockerfile.web" -t "fin-daily-web:$TAG" \
  --label "org.opencontainers.image.revision=$REV" \
  --label "com.fin-daily.ci-branch=test" \
  --build-arg "NODE_IMAGE=$NODE_IMAGE" --build-arg "NGINX_IMAGE=$NGINX_IMAGE" \
  --build-arg "VITE_BASE_PATH=$BASE" --build-arg "FRONTEND_BUILD_ID=$TAG" \
  --secret "id=frontend_env,src=$DEPLOY/.env" "$RELEASE/src"

CID=$(compose ps -q web)
OLD_IMAGE=''
if [[ -n "$CID" ]]; then
  OLD_IMAGE=$(docker inspect -f '{{.Image}}' "$CID")
  docker tag "$OLD_IMAGE" "fin-daily-web:before-$TAG"
fi
CHANGED=0
rollback() {
  rc=$?
  trap - ERR
  if [[ "$CHANGED" == 1 ]]; then
    compose logs --no-color --tail 100 web >"$RELEASE/failure.log" 2>&1 || true
    if [[ -n "$OLD_IMAGE" ]]; then
      docker tag "$OLD_IMAGE" fin-daily-web:latest
      compose up -d --no-deps --no-build --pull never web || true
      echo "web 已回滚；失败日志：$RELEASE/failure.log"
    fi
  fi
  exit "$rc"
}
trap rollback ERR
docker tag "fin-daily-web:$TAG" fin-daily-web:latest
CHANGED=1
# 只重建 web，不构建/启动/重建 backend 或 api。
compose up -d --no-deps --no-build --pull never web
CID=$(compose ps -q web)
[[ "$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$CID")" == "$REV" ]]
docker exec "$CID" nginx -t
PORT=$(compose port web 80 | head -n 1 | awk -F: '{print $NF}')
[[ "$PORT" =~ ^[0-9]+$ ]]
URL="http://127.0.0.1:$PORT"
READY=0
for ((n=0; n<30; n++)); do
  if curl -fsS --max-time 5 "$URL$BASE?ci=$TAG" -o "$RELEASE/index-check.html"; then READY=1; break; fi
  sleep 2
done
[[ "$READY" == 1 ]]
ASSET=$(sed -n 's/.*src="\([^"]*\.js\)".*/\1/p' "$RELEASE/index-check.html" | head -n 1)
[[ "$ASSET" == "$BASE"assets/* ]]
TYPE=$(curl -fsS --max-time 15 -o /dev/null -w '%{content_type}' "$URL$ASSET")
[[ "$TYPE" == *javascript* ]]
printf 'component=web\nbranch=test\nrevision=%s\nimage=fin-daily-web:%s\nasset=%s\n' "$REV" "$TAG" "$ASSET" >"$RELEASE/release.txt"
trap - ERR
echo "web 部署成功：$REV，入口 $ASSET；backend 未重建"
REMOTE
