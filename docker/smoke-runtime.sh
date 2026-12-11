#!/usr/bin/env bash
# CI-only disposable deployment: do not use against a production volume.
set -euo pipefail
cd "$(dirname "$0")/.."
test ! -e docker/.env || { echo 'Refusing to overwrite docker/.env'; exit 1; }
cp docker/.env.example docker/.env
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
bash -n docker/start.sh docker/deploy.sh
"${compose[@]}" build
"${compose[@]}" up -d --wait --wait-timeout 240
test "$("${compose[@]}" ps -q | wc -l)" -eq 1
status() { "${compose[@]}" exec -T web python /app/supervise.py --status; }
before="$(status)"
for endpoint in /health /api/2.0/mlflow/experiments/search /api/2.0/mlflow-artifacts/artifacts/; do
    test "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:18501$endpoint")" = 401
done
"${compose[@]}" exec -T web python /app/supervise.py --check
curl --fail --silent http://127.0.0.1:18000/healthz >/dev/null
pid="$(python -c 'import json,sys; print(json.load(sys.stdin)["mlflow"]["pid"])' <<<"$before")"
"${compose[@]}" exec -T web python -c 'import os, signal, sys; os.kill(int(sys.argv[1]), signal.SIGTERM)' "$pid"
for _ in $(seq 1 90); do
    if after="$(status)" && python -c 'import json,sys; old,new=map(json.loads,sys.argv[1:]); assert new["mlflow"]["pid"] and new["mlflow"]["pid"] != old["mlflow"]["pid"]; assert all(new[k]["pid"] == old[k]["pid"] for k in ("api","execute","score","export"))' "$before" "$after" 2>/dev/null &&
       "${compose[@]}" exec -T web python /app/supervise.py --check; then
        break
    fi
    curl --fail --silent http://127.0.0.1:18000/healthz >/dev/null
    sleep 1
done
"${compose[@]}" exec -T web python /app/supervise.py --check
after="$(status)"
python -c 'import json,sys; old,new=map(json.loads,sys.argv[1:]); assert new["mlflow"]["pid"] != old["mlflow"]["pid"]; assert all(new[k]["pid"] == old[k]["pid"] for k in ("api","execute","score","export"))' "$before" "$after"
"${compose[@]}" restart web
"${compose[@]}" up -d --wait --wait-timeout 240
"${compose[@]}" exec -T web python /app/supervise.py --check
