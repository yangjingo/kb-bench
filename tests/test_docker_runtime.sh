#!/usr/bin/env bash
# CI-only disposable deployment: do not use against a production volume.
set -euo pipefail
cd "$(dirname "$0")/.."
test ! -e docker/.env || { echo 'Refusing to overwrite docker/.env'; exit 1; }
: > docker/.env
export PORT=18000 MLFLOW_PORT=18501
compose=(docker compose --env-file docker/.env -f docker/docker-compose.yml -p kb-bench-ci)
cleanup() {
    local status=$?
    if (( status != 0 )); then
        "${compose[@]}" logs --tail=120 || true
    fi
    "${compose[@]}" down -v --remove-orphans || true
    rm -f docker/.env
}
trap cleanup EXIT
test "$("${compose[@]}" config --services)" = web
bash -n docker/start.sh
export KB_IMAGE=kb-bench:runtime-test
docker build -f docker/Dockerfile -t "$KB_IMAGE" .
docker run --rm --network none "$KB_IMAGE" bash -ec '
    for cli in pi opencode dsh claude; do timeout 30 "$cli" --version; done
'
"${compose[@]}" up -d --wait --wait-timeout 240
test "$("${compose[@]}" ps -q | wc -l)" -eq 1
for endpoint in /health /api/2.0/mlflow/experiments/search /api/2.0/mlflow-artifacts/artifacts/; do
    test "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:18501$endpoint")" = 401
done
"${compose[@]}" exec -T web bash /app/start.sh --check
container="$("${compose[@]}" ps -q web)"
before="$(docker inspect -f '{{.RestartCount}}' "$container")"
pid="$("${compose[@]}" exec -T web awk '$1 == "mlflow" {print $2}' /run/kb-bench/processes | tr -d '\r')"
"${compose[@]}" exec -T web bash -c 'kill -TERM "$1"' _ "$pid"
for _ in $(seq 1 120); do
    after="$(docker inspect -f '{{.RestartCount}}' "$container")"
    if (( after > before )) && "${compose[@]}" exec -T web bash /app/start.sh --check; then
        break
    fi
    sleep 1
done
(( after > before ))
"${compose[@]}" exec -T web bash /app/start.sh --check
"${compose[@]}" restart web
"${compose[@]}" up -d --wait --wait-timeout 240
"${compose[@]}" exec -T web bash /app/start.sh --check
