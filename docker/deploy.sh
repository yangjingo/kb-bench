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

# 2) 构建并启动
echo "==> 构建镜像"
docker compose -f docker/docker-compose.yml build
echo "==> 启动服务"
docker compose -f docker/docker-compose.yml up -d

# 3) 健康检查
PORT="${PORT:-8000}"
echo "==> 等待健康检查（最长 60s）"
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1; then
    echo "==> 服务已就绪: http://127.0.0.1:${PORT}"
    docker compose -f docker/docker-compose.yml ps
    exit 0
  fi
  sleep 2
done
echo "==> 健康检查超时，最近日志："
docker compose -f docker/docker-compose.yml logs --tail=50
exit 1
