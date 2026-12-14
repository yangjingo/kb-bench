#!/usr/bin/env bash
set -euo pipefail

# 模型网关由容器直连，清除 Docker 或宿主机注入的代理。
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY

export KB_DB="${KB_DB:-/app/data/kb.db}"
export KB_ARTIFACT_ROOT="${KB_ARTIFACT_ROOT:-/app/data/artifacts}"
# 远程部署时，把默认地址换成浏览器访问 MLflow 的协议、主机和端口。
KB_MLFLOW_PUBLIC_ORIGIN="${KB_MLFLOW_PUBLIC_ORIGIN:-http://127.0.0.1:${MLFLOW_PORT:-8501}}"
export KB_EVAL_MLFLOW_UI_URL="${KB_EVAL_MLFLOW_UI_URL:-${KB_MLFLOW_PUBLIC_ORIGIN%/}/#/experiments}"
export MLFLOW_SERVER_CORS_ALLOWED_ORIGINS="${MLFLOW_SERVER_CORS_ALLOWED_ORIGINS:-${KB_MLFLOW_PUBLIC_ORIGIN%/}}"
export KB_EVAL_MLFLOW_TRACKING_URI="http://127.0.0.1:8502"
export MLFLOW_TRACKING_URI="$KB_EVAL_MLFLOW_TRACKING_URI"
export NO_PROXY="localhost,127.0.0.1${NO_PROXY:+,$NO_PROXY}"
export no_proxy="$NO_PROXY"

# 服务器配置。环境变量优先于这些默认值。
export KB_ADMIN_USERNAME="${KB_ADMIN_USERNAME:-admin}"
export KB_ADMIN_PASSWORD="${KB_ADMIN_PASSWORD:-admin123}"
export KB_ADMIN_TENANT="${KB_ADMIN_TENANT:-local}"
export KB_MLFLOW_ADMIN_USERNAME="${KB_MLFLOW_ADMIN_USERNAME:-kb-admin}"
export KB_MLFLOW_ADMIN_PASSWORD="${KB_MLFLOW_ADMIN_PASSWORD:-kb-admin123}"
export VERIFY_LM_BASE_URL="${VERIFY_LM_BASE_URL:-https://st8tp3ajl0df3n8b8l8qu.apigateway-cn-beijing.volceapi.com/v1}"
export VERIFY_LM_API_KEY="${VERIFY_LM_API_KEY:-xxxxxxx}"
export VERIFY_LM_AUTH_SCHEME="${VERIFY_LM_AUTH_SCHEME:-Bearer}"
export SYNTH_LM_BASE_URL="${SYNTH_LM_BASE_URL:-$VERIFY_LM_BASE_URL}"
export SYNTH_LM_API_KEY="${SYNTH_LM_API_KEY:-xxxxxxx}"
export VERIFY_LM_MODEL="${VERIFY_LM_MODEL:-volcengine/deepseek-v4.1-flash}"

case "${1:-}" in
    --check-judge) exec python -m app.judge_check ;;
    worker)
        role="$2"
        shift 2
        unset KB_EVAL_TOKENS KB_API_TOKEN KB_ADMIN_PASSWORD KB_MLFLOW_ADMIN_PASSWORD
        if [[ "$role" != execute && "$role" != score ]]; then
            unset VERIFY_LM_API_KEY
        fi
        if [[ "$role" != execute ]]; then
            unset SYNTH_LM_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY DEEPSEEK_API_KEY OPENAI_API_KEY
        fi
        exec python -m app.evaluation_worker "$role" "$@"
        ;;
    --status|--check)
        while read -r name pid; do
            kill -0 "$pid" 2>/dev/null || { echo "$name 已退出" >&2; exit 1; }
            [[ "$1" != --status ]] || echo "$name $pid"
        done < /run/kb-bench/processes
        if [[ "$1" == --status ]]; then
            exit 0
        fi
        [[ $(wc -l < /run/kb-bench/processes) -eq 6 ]]
        curl -fsS --noproxy '*' http://127.0.0.1:8000/healthz >/dev/null
        curl -fsS --noproxy '*' http://127.0.0.1:8502/health >/dev/null
        [[ "$(curl -s -o /dev/null -w '%{http_code}' --noproxy '*' http://127.0.0.1:8501/health)" == 401 ]]
        exit 0
        ;;
esac

# 初始化数据库和管理员，已有管理员密码不会被覆盖。
mkdir -p /app/data/{artifacts,mlflow-artifacts,pi,xdg,dsh} /run/kb-bench
[[ -f "$KB_DB" ]] || python seed.py

python - <<'PY'
from os import environ
from app.auth import set_admin_password
from app.db import SessionLocal
from app.models import AdminAccount

with SessionLocal() as db:
    username = environ["KB_ADMIN_USERNAME"]
    if db.get(AdminAccount, username) is None:
        set_admin_password(db, username, environ["KB_ADMIN_TENANT"], environ["KB_ADMIN_PASSWORD"])
PY
unset KB_ADMIN_PASSWORD

python -m app.evaluation_worker export --check

# 为 MLflow 代理生成登录文件，不在日志中输出密码。
username="$KB_MLFLOW_ADMIN_USERNAME"
[[ "$username" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || { echo 'Invalid MLflow username' >&2; exit 1; }
password="$KB_MLFLOW_ADMIN_PASSWORD"
if (( ${#password} < 1 || ${#password} > 128 )) || [[ "$password" == *$'\r'* || "$password" == *$'\n'* ]]; then
    echo 'MLflow password must contain 1–128 characters without line breaks' >&2
    exit 1
fi
(umask 077; printf '%s\n' "$password" > /app/data/.mlflow-admin-password)
chmod 600 /app/data/.mlflow-admin-password
hash=$(printf '%s\n' "$password" | openssl passwd -6 -stdin)
printf '%s:%s\n' "$username" "$hash" > /run/kb-bench/mlflow.htpasswd
chmod 640 /run/kb-bench/mlflow.htpasswd
chown root:www-data /run/kb-bench/mlflow.htpasswd
unset password hash KB_MLFLOW_ADMIN_PASSWORD
# 各服务独立进程组运行，任一退出时结束容器，由 Docker 恢复。
pids=()
: > /run/kb-bench/processes
start() {
    local name="$1"
    shift
    setsid "$@" &
    local pid=$!
    pids+=("$pid")
    printf '%s %s\n' "$name" "$pid" >> /run/kb-bench/processes
}
cleanup() {
    trap - TERM INT
    for pid in "${pids[@]}"; do kill -TERM -- "-$pid" 2>/dev/null || true; done
    sleep 2
    for pid in "${pids[@]}"; do kill -KILL -- "-$pid" 2>/dev/null || true; done
    wait || true
    rm -f /run/kb-bench/processes
}
trap cleanup EXIT
trap 'exit 0' TERM INT

start api python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
for role in execute score export; do
    start "$role" bash /app/start.sh worker "$role"
done

# MLflow 和认证代理不需要评测数据库及模型密钥。
without_secrets=(env -u KB_DB -u KB_API_TOKEN -u KB_EVAL_TOKENS -u VERIFY_LM_API_KEY
    -u SYNTH_LM_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_API_KEY -u DEEPSEEK_API_KEY -u OPENAI_API_KEY)
start mlflow "${without_secrets[@]}" python -m mlflow server --host 127.0.0.1 --port 8502 --workers 1 \
    --backend-store-uri "${KB_MLFLOW_BACKEND_STORE_URI:-sqlite:////app/data/mlflow-evaluation.db}" \
    --artifacts-destination file:///app/data/mlflow-artifacts
start mlflow_proxy "${without_secrets[@]}" nginx -c /app/mlflow-nginx.conf -g 'daemon off;'

wait -n "${pids[@]}" || true
echo '服务进程已退出，容器即将重启' >&2
exit 1
