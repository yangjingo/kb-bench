#!/usr/bin/env bash
# KB-Bench 部署：构建镜像并启动。配置（凭据 + 网络代理/镜像源）在 docker/.env。
set -euo pipefail
cd "$(dirname "$0")/.."   # 仓库根

# 1) 配置检查
if [[ ! -f docker/.env ]]; then
  cp docker/.env.example docker/.env
  echo "==> 已生成 docker/.env，请填写凭据与网络配置后重新执行"
  exit 1
fi
docker compose version >/dev/null 2>&1 || { echo "==> 需要 Docker Compose v2（docker compose）"; exit 1; }
compose=(docker compose --env-file docker/.env -f docker/docker-compose.yml)

# 2) 构建并启动
echo "==> 构建镜像"
"${compose[@]}" build
echo "==> 启动 Web 和 Worker 并等待健康检查"
if ! "${compose[@]}" up -d --wait --wait-timeout 75; then
  "${compose[@]}" ps -a
  "${compose[@]}" logs --tail=50
  exit 1
fi
binding=$("${compose[@]}" port web 8000)
echo "==> 服务已就绪: http://127.0.0.1:${binding##*:}"
"${compose[@]}" ps
