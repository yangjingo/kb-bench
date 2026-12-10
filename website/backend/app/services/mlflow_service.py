"""MLflow 运行记录：每次在线提交 = 一次 run（<Q, ANS> + 在线裁判判决留档）。

- 跟踪库：sqlite:///<仓库根>/mlflow.db（MLFLOW_TRACKING_URI 可覆盖）
- 实验：kb-bench-web（MLFLOW_EXPERIMENT_WEB 可覆盖）
- MLflow UI 入口：MLFLOW_UI_URL（默认 http://127.0.0.1:8500，
  本地起 UI：`mlflow ui --backend-store-uri sqlite:///<仓库根>/mlflow.db --port 8500`）
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))  # website/backend/app/services
sys.path.insert(0, os.path.abspath(os.path.join(_HERE, "..", "..", "..")))  # 仓库根

from dotenv import load_dotenv  # noqa: E402
from src.harness.paths import REPO_ROOT, ENV_PATH  # noqa: E402

load_dotenv(ENV_PATH)

TRACKING_URI = os.getenv("MLFLOW_TRACKING_URI", "sqlite:///" + os.path.join(REPO_ROOT, "mlflow.db"))
EXPERIMENT = os.getenv("MLFLOW_EXPERIMENT_WEB", "kb-bench-web")
UI_URL = os.getenv("MLFLOW_UI_URL", "http://127.0.0.1:8500")


def _absolutize(uri: str) -> str:
    """.env 里容器时代的相对 URI（如 sqlite:///mlflow.db）→ 锚定仓库根（CWD 无关）。"""
    if uri.startswith("sqlite:///") and not uri.startswith("sqlite:////"):
        path = uri[len("sqlite:///"):]
        if path and not os.path.isabs(path):
            return "sqlite:///" + os.path.join(REPO_ROOT, path)
    return uri


TRACKING_URI = _absolutize(TRACKING_URI)
ARTIFACT_LOCATION = "file:///" + os.path.join(
    REPO_ROOT, os.path.normpath(os.getenv("MLFLOW_ARTIFACT_ROOT", "mlartifacts")).lstrip(".\\/")
)


def _mlflow():
    import mlflow  # 延迟导入：非提交路径不背 mlflow 启动成本

    mlflow.set_tracking_uri(TRACKING_URI)
    return mlflow


def log_submission(
    *,
    sub_id: str,
    model: str,
    harness: str,
    evalset_version: str,
    config: str,
    note: str,
    status: str,
    overall: float,
    retrieval_hit: float,
    results,
    bank: list,
) -> dict:
    """一次提交 = 一次 run：params 提交元数据，metrics 榜单指标，artifact 逐题 <Q, ANS, 判决>。"""
    mlflow = _mlflow()
    from mlflow.tracking import MlflowClient

    client = MlflowClient(tracking_uri=TRACKING_URI)
    exp = client.get_experiment_by_name(EXPERIMENT)
    if exp is None:
        exp_id = client.create_experiment(EXPERIMENT, artifact_location=ARTIFACT_LOCATION)
    else:
        exp_id = exp.experiment_id
    by_id = {b.get("id"): b for b in (bank or []) if isinstance(b, dict)}

    rows = []
    for r in results or []:
        item = r.model_dump(by_alias=True) if hasattr(r, "model_dump") else dict(r)
        q = by_id.get(item.get("id"), {})
        rows.append({
            "id": item.get("id"),
            "Q": q.get("q", ""),
            "ANS_ref": q.get("ref", ""),
            "judge_metric": q.get("metric", ""),
            "judge_pass": bool(item.get("pass")),
            "retrieval_hit": bool(item.get("retrieval_hit")),
            "difficulty": item.get("difficulty") or "",
            "question_type": item.get("question_type") or "",
        })

    with mlflow.start_run(run_name=f"submit:{model}×{harness}", experiment_id=exp_id) as run:
        mlflow.set_tags({
            "source": "web-submission",
            "sub_id": sub_id,
            "status": status,
            "model": model,
            "harness": harness,
        })
        mlflow.log_params({
            "model": model,
            "harness": harness,
            "evalset_version": evalset_version,
            "config": config,
            "note": note,
            "n_items": len(rows),
        })
        mlflow.log_metric("overall", float(overall or 0.0))
        mlflow.log_metric("retrieval_hit", float(retrieval_hit or 0.0))
        mlflow.log_metric("n_pass", float(sum(1 for x in rows if x["judge_pass"])))
        if rows:
            mlflow.log_dict({"items": rows}, "qa_judge.json")
        return {
            "run_id": run.info.run_id,
            "experiment": EXPERIMENT,
            "ui_url": f"{UI_URL}/#/experiments",
        }


def list_runs(limit: int = 20) -> list[dict]:
    """最近提交 run（新→旧），供前端 Runs 表。"""
    from mlflow.tracking import MlflowClient

    client = MlflowClient(tracking_uri=TRACKING_URI)
    exp = client.get_experiment_by_name(EXPERIMENT)
    if not exp:
        return []
    runs = client.search_runs(
        [exp.experiment_id], order_by=["attributes.start_time DESC"], max_results=limit
    )
    out = []
    for r in runs:
        out.append({
            "run_id": r.info.run_id,
            "name": r.data.tags.get("mlflow.runName", ""),
            "model": r.data.params.get("model", ""),
            "harness": r.data.params.get("harness", ""),
            "evalset_version": r.data.params.get("evalset_version", ""),
            "status": r.data.tags.get("status", ""),
            "overall": r.data.metrics.get("overall"),
            "n_pass": r.data.metrics.get("n_pass"),
            "n_items": int(float(r.data.params.get("n_items", "0") or 0)),
            "start_time": r.info.start_time,
            "ui_url": f"{UI_URL}/#/experiments/{exp.experiment_id}/runs/{r.info.run_id}",
        })
    return out


def info() -> dict:
    evaluation_ui = os.environ.get("KB_EVAL_MLFLOW_UI_URL") or "http://127.0.0.1:8501/#/experiments"
    return {"ui_url": UI_URL, "evaluation_ui_url": evaluation_ui, "tracking_uri": TRACKING_URI,
            "experiment": EXPERIMENT}
