#!/usr/bin/env bash
# CI-only disposable deployment: do not use against a production volume.
set -euo pipefail
cd "$(dirname "$0")/.."
test ! -e docker/.env || { echo 'Refusing to load docker/.env in the runtime test'; exit 1; }
export PORT=18000 MLFLOW_PORT=18501 MLFLOW_BIND_HOST=127.0.0.1
export KB_CONTAINER_NAME=kb-bench-ci KB_IMAGE=kb-bench:runtime-test
override=$(mktemp)
cat > "$override" <<'YAML'
services:
  kb-bench:
    volumes:
      - ci-data:/app/data
volumes:
  ci-data:
YAML
compose=(docker compose -f docker/docker-compose.yml -f "$override" -p kb-bench-ci)
cleanup() {
    local status=$?
    if (( status != 0 )); then
        "${compose[@]}" logs --tail=120 || true
    fi
    "${compose[@]}" down -v --remove-orphans || true
    rm -f "$override"
}
trap cleanup EXIT
test "$("${compose[@]}" config --services)" = kb-bench
bash -n docker/start.sh
docker build -f docker/Dockerfile -t "$KB_IMAGE" .
docker run --rm --network none "$KB_IMAGE" bash -ec '
    for cli in pi opencode claude; do timeout 30 "$cli" --version; done
'
"${compose[@]}" up -d --wait --wait-timeout 240
test "$("${compose[@]}" ps -q | wc -l)" -eq 1
for endpoint in /health /api/2.0/mlflow/experiments/search /api/2.0/mlflow-artifacts/artifacts/; do
    test "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:18501$endpoint")" = 401
done
"${compose[@]}" exec -T kb-bench bash /app/start.sh --check
roles="$("${compose[@]}" exec -T kb-bench bash /app/start.sh --status | awk '{print $1}' | paste -sd ' ')"
test "$roles" = "api score export mlflow mlflow_proxy"
container="$("${compose[@]}" ps -q kb-bench)"
before="$(docker inspect -f '{{.RestartCount}}' "$container")"
pid="$("${compose[@]}" exec -T kb-bench awk '$1 == "mlflow" {print $2}' /run/kb-bench/processes | tr -d '\r')"
"${compose[@]}" exec -T kb-bench bash -c 'kill -TERM "$1"' _ "$pid"
for _ in $(seq 1 120); do
    after="$(docker inspect -f '{{.RestartCount}}' "$container")"
    if (( after > before )) && "${compose[@]}" exec -T kb-bench bash /app/start.sh --check; then
        break
    fi
    sleep 1
done
(( after > before ))
"${compose[@]}" exec -T kb-bench bash /app/start.sh --check
"${compose[@]}" restart kb-bench
"${compose[@]}" up -d --wait --wait-timeout 240
"${compose[@]}" exec -T kb-bench bash /app/start.sh --check
