#!/usr/bin/env bash
set -euo pipefail

export KB_DB="${KB_DB:-/app/data/kb.db}"
export KB_ARTIFACT_ROOT="${KB_ARTIFACT_ROOT:-/app/data/artifacts}"
export KB_EVAL_MLFLOW_TRACKING_URI="http://127.0.0.1:8502"
export MLFLOW_TRACKING_URI="$KB_EVAL_MLFLOW_TRACKING_URI"
export NO_PROXY="localhost,127.0.0.1${NO_PROXY:+,$NO_PROXY}"
export no_proxy="$NO_PROXY"

# 以下参数通过 docker/.env 或容器环境变量配置。
# KB_ADMIN_USERNAME、KB_ADMIN_PASSWORD、KB_ADMIN_TENANT 用于首次创建管理员。
# KB_MLFLOW_ADMIN_USERNAME、KB_MLFLOW_ADMIN_PASSWORD 配置 MLflow 操作员。
# VERIFY_LM_BASE_URL、VERIFY_LM_API_KEY、VERIFY_LM_AUTH_SCHEME 配置竞技场网关。
# KB_MODEL_DSV41、KB_MODEL_GLM51、KB_MODEL_QWEN4、KB_MODEL_MINIMAX、KB_MODEL_KIMI 指定竞技场模型。
# SYNTH_LM_BASE_URL、SYNTH_LM_API_KEY、SYNTH_LM_AUTH_SCHEME 配置第二个网关。
# KB_DATABASE_URL 与 KB_EXECUTE_DATABASE_URL、KB_SCORE_DATABASE_URL、KB_EXPORT_DATABASE_URL 指向同一个 PostgreSQL。
# KB_JUDGE_MODE=online 时 VERIFY_LM_MODEL 指定公开题集裁判。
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

worker() {
    local role="$1"
    shift
    if [[ "${KB_WORKER_DATABASE_MODE:-sqlite}" == postgresql ]]; then
        case "$role" in
            execute) export KB_DATABASE_URL="$KB_EXECUTE_DATABASE_URL" ;;
            score) export KB_DATABASE_URL="$KB_SCORE_DATABASE_URL" ;;
            export) export KB_DATABASE_URL="$KB_EXPORT_DATABASE_URL" ;;
        esac
    fi
    unset KB_EXECUTE_DATABASE_URL KB_SCORE_DATABASE_URL KB_EXPORT_DATABASE_URL KB_EVAL_TOKENS KB_API_TOKEN KB_ADMIN_PASSWORD KB_MLFLOW_ADMIN_PASSWORD
    if [[ "$role" != execute && ( "$role" != score || "${KB_JUDGE_MODE:-objective}" != online ) ]]; then
        unset VERIFY_LM_API_KEY
    fi
    if [[ "$role" != execute ]]; then
        unset SYNTH_LM_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY DEEPSEEK_API_KEY OPENAI_API_KEY
    fi
    exec python -m app.evaluation_worker "$role" "$@"
}

if [[ "${1:-}" == worker ]]; then
    shift
    worker "$@"
fi

# 查看各进程状态；健康检查还会检查三个 HTTP 服务。
if [[ "${1:-}" == --status || "${1:-}" == --check ]]; then
    while read -r name pid; do
        kill -0 "$pid" 2>/dev/null || { echo "$name 已退出" >&2; exit 1; }
        [[ "${1:-}" != --status ]] || echo "$name $pid"
    done < /run/kb-bench/processes
    if [[ "${1:-}" == --check ]]; then
        [[ $(wc -l < /run/kb-bench/processes) -eq 6 ]]
        curl -fsS --noproxy '*' http://127.0.0.1:8000/healthz >/dev/null
        curl -fsS --noproxy '*' http://127.0.0.1:8502/health >/dev/null
        [[ "$(curl -s -o /dev/null -w '%{http_code}' --noproxy '*' http://127.0.0.1:8501/health)" == 401 ]]
    fi
    exit
fi

# 初始化数据库和管理员，已有管理员密码不会被覆盖。
mkdir -p /app/data/{artifacts,mlflow-artifacts,pi,xdg,dsh} /run/kb-bench
if [[ -n "${KB_DATABASE_URL:-}" ]]; then
    : "${KB_EXECUTE_DATABASE_URL:?Set the execution database role}"
    : "${KB_SCORE_DATABASE_URL:?Set the scoring database role}"
    : "${KB_EXPORT_DATABASE_URL:?Set the export database role}"
    export KB_WORKER_DATABASE_MODE=postgresql
    python -m alembic upgrade head
else
    export KB_WORKER_DATABASE_MODE=sqlite
    [[ -f "$KB_DB" ]] || python seed.py
fi

if [[ -n "${KB_ADMIN_PASSWORD:-}" ]]; then
    python -c 'import os; from app.db import SessionLocal; from app.auth import set_admin_password; from app.models import AdminAccount; u=os.environ.get("KB_ADMIN_USERNAME") or "admin"; t=os.environ.get("KB_ADMIN_TENANT") or "local"; db=SessionLocal(); account=db.get(AdminAccount,u); set_admin_password(db,u,t,os.environ["KB_ADMIN_PASSWORD"]) if account is None else None; db.close()'
fi
unset KB_ADMIN_PASSWORD

for role in execute score export; do
    (worker "$role" --check)
done

# 为 MLflow 代理生成登录文件，不在日志中输出密码。
username="$KB_MLFLOW_ADMIN_USERNAME"
[[ "$username" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || { echo 'Invalid MLflow username' >&2; exit 1; }
password_file=/app/data/.mlflow-admin-password
printf '%s\n' "$KB_MLFLOW_ADMIN_PASSWORD" > "$password_file"
chmod 600 "$password_file"
password=$(<"$password_file")
if (( ${#password} < 1 || ${#password} > 128 )) || [[ "$password" == *$'\r'* || "$password" == *$'\n'* ]]; then
    echo 'MLflow password must contain 1–128 characters without line breaks' >&2
    exit 1
fi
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

start api env -u KB_EXECUTE_DATABASE_URL -u KB_SCORE_DATABASE_URL -u KB_EXPORT_DATABASE_URL \
    python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
for role in execute score export; do
    start "$role" bash /app/start.sh worker "$role"
done

# MLflow 和认证代理不需要评测数据库及模型密钥。
without_secrets=(env -u KB_DATABASE_URL -u KB_EXECUTE_DATABASE_URL -u KB_SCORE_DATABASE_URL
    -u KB_EXPORT_DATABASE_URL -u KB_API_TOKEN -u KB_EVAL_TOKENS -u VERIFY_LM_API_KEY
    -u SYNTH_LM_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_API_KEY -u DEEPSEEK_API_KEY -u OPENAI_API_KEY)
start mlflow "${without_secrets[@]}" python -m mlflow server --host 127.0.0.1 --port 8502 --workers 1 \
    --backend-store-uri "${KB_MLFLOW_BACKEND_STORE_URI:-sqlite:////app/data/mlflow-evaluation.db}" \
    --artifacts-destination file:///app/data/mlflow-artifacts
start mlflow_proxy "${without_secrets[@]}" nginx -c /app/mlflow-nginx.conf -g 'daemon off;'

wait -n "${pids[@]}" || true
echo '服务进程已退出，容器即将重启' >&2
exit 1
