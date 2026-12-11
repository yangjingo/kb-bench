"""Administrator URLs and read access to published historical MLflow runs."""


import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))  # website/backend/app/services
sys.path.insert(0, os.path.abspath(os.path.join(_HERE, "..", "..", "..")))  # 仓库根

from dotenv import load_dotenv  # noqa: E402
from src.harness.paths import REPO_ROOT, ENV_PATH  # noqa: E402

load_dotenv(ENV_PATH)

TRACKING_URI = os.getenv("MLFLOW_TRACKING_URI", "sqlite:///" + os.path.join(REPO_ROOT, "mlflow.db"))
EXPERIMENT = os.getenv("MLFLOW_EXPERIMENT_WEB", "kb-bench-web")
UI_URL = os.getenv("MLFLOW_UI_URL") or os.environ.get("KB_EVAL_MLFLOW_UI_URL", "http://127.0.0.1:8501").split("#", 1)[0].rstrip("/")


def _absolutize(uri: str) -> str:
    """.env 里容器时代的相对 URI（如 sqlite:///mlflow.db）→ 锚定仓库根（CWD 无关）。"""
    if uri.startswith("sqlite:///") and not uri.startswith("sqlite:////"):
        path = uri[len("sqlite:///"):]
        if path and not os.path.isabs(path):
            return "sqlite:///" + os.path.join(REPO_ROOT, path)
    return uri


TRACKING_URI = _absolutize(TRACKING_URI)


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
