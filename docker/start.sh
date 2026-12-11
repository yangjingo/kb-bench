#!/usr/bin/env bash
set -euo pipefail

export KB_DB="${KB_DB:-/app/data/kb.db}"
export KB_ARTIFACT_ROOT="${KB_ARTIFACT_ROOT:-/app/data/artifacts}"
export KB_EVAL_MLFLOW_TRACKING_URI="${KB_EVAL_MLFLOW_TRACKING_URI:-http://127.0.0.1:8501}"
export MLFLOW_TRACKING_URI="$KB_EVAL_MLFLOW_TRACKING_URI"
export NO_PROXY="localhost,127.0.0.1${NO_PROXY:+,$NO_PROXY}"
export no_proxy="$NO_PROXY"

data_dir="$(dirname "$KB_DB")"
mkdir -p "$data_dir/mlflow-artifacts" "$KB_ARTIFACT_ROOT"
if [[ -n "${KB_DATABASE_URL:-}" ]]; then
    : "${KB_EXECUTE_DATABASE_URL:?Set the execution database role}"
    : "${KB_SCORE_DATABASE_URL:?Set the scoring database role}"
    : "${KB_EXPORT_DATABASE_URL:?Set the export database role}"
    export KB_WORKER_DATABASE_MODE=postgresql
    python -m alembic upgrade head
else
    export KB_WORKER_DATABASE_MODE=sqlite
    if [[ ! -f "$KB_DB" ]]; then
        python seed.py
    fi
fi

worker() {
    role="$1"
    shift
    if [[ "$KB_WORKER_DATABASE_MODE" == postgresql ]]; then
        case "$role" in
            execute) export KB_DATABASE_URL="$KB_EXECUTE_DATABASE_URL" ;;
            score) export KB_DATABASE_URL="$KB_SCORE_DATABASE_URL" ;;
            export) export KB_DATABASE_URL="$KB_EXPORT_DATABASE_URL" ;;
        esac
    fi
    unset KB_EXECUTE_DATABASE_URL KB_SCORE_DATABASE_URL KB_EXPORT_DATABASE_URL KB_EVAL_TOKENS KB_API_TOKEN
    if [[ "$role" != execute ]]; then
        unset VERIFY_LM_API_KEY SYNTH_LM_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY DEEPSEEK_API_KEY OPENAI_API_KEY
    fi
    exec python -m app.evaluation_worker "$role" "$@"
}

for role in execute score export; do
    (worker "$role" --check)
done

pids=()
stop() {
    if (( ${#pids[@]} )); then
        kill -TERM "${pids[@]}" 2>/dev/null || true
        wait "${pids[@]}" 2>/dev/null || true
    fi
}
trap stop EXIT
trap 'exit 0' TERM INT

env -u KB_EXECUTE_DATABASE_URL -u KB_SCORE_DATABASE_URL -u KB_EXPORT_DATABASE_URL \
    python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 &
pids+=("$!")

mlflow_args=(--host 0.0.0.0 --port 8501 --workers 1
    --backend-store-uri "${KB_MLFLOW_BACKEND_STORE_URI:-sqlite:///$data_dir/mlflow-evaluation.db}"
    --artifacts-destination "file://$data_dir/mlflow-artifacts")
if [[ -n "${KB_MLFLOW_ALLOWED_HOSTS:-}" ]]; then
    mlflow_args+=(--allowed-hosts "$KB_MLFLOW_ALLOWED_HOSTS")
fi
env -u KB_DATABASE_URL -u KB_EXECUTE_DATABASE_URL -u KB_SCORE_DATABASE_URL -u KB_EXPORT_DATABASE_URL \
    -u KB_API_TOKEN -u KB_EVAL_TOKENS -u VERIFY_LM_API_KEY -u SYNTH_LM_API_KEY \
    -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_API_KEY -u DEEPSEEK_API_KEY -u OPENAI_API_KEY \
    python -m mlflow server "${mlflow_args[@]}" &
pids+=("$!")

for role in execute score export; do
    worker "$role" &
    pids+=("$!")
done

result=0
wait -n "${pids[@]}" || result=$?
echo "A KB-Bench service exited with status $result" >&2
exit "$((result == 0 ? 1 : result))"
