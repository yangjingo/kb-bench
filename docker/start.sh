#!/usr/bin/env bash
set -euo pipefail

export KB_DB="${KB_DB:-/app/data/kb.db}"
export KB_ARTIFACT_ROOT="${KB_ARTIFACT_ROOT:-/app/data/artifacts}"
export KB_EVAL_MLFLOW_TRACKING_URI="${KB_EVAL_MLFLOW_TRACKING_URI:-http://127.0.0.1:8502}"
export MLFLOW_TRACKING_URI="$KB_EVAL_MLFLOW_TRACKING_URI"
export NO_PROXY="localhost,127.0.0.1${NO_PROXY:+,$NO_PROXY}"
export no_proxy="$NO_PROXY"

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
    unset KB_EXECUTE_DATABASE_URL KB_SCORE_DATABASE_URL KB_EXPORT_DATABASE_URL KB_EVAL_TOKENS KB_API_TOKEN KB_MLFLOW_ADMIN_PASSWORD
    if [[ "$role" != execute ]]; then
        unset VERIFY_LM_API_KEY SYNTH_LM_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_API_KEY DEEPSEEK_API_KEY OPENAI_API_KEY
    fi
    exec python -m app.evaluation_worker "$role" "$@"
}

if [[ "${1:-}" == worker ]]; then
    shift
    worker "$@"
fi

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

for role in execute score export; do
    (worker "$role" --check)
done

exec python /app/supervise.py
