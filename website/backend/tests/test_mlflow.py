"""Read historical submission runs from an isolated MLflow database."""

import importlib

from mlflow import MlflowClient


def test_list_historical_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}")
    monkeypatch.setenv("MLFLOW_EXPERIMENT_WEB", "test-web")
    from app.services import mlflow_service

    service = importlib.reload(mlflow_service)
    client = MlflowClient(tracking_uri=service.TRACKING_URI)
    experiment_id = client.create_experiment(service.EXPERIMENT, artifact_location=tmp_path.as_uri())
    run = client.create_run(experiment_id, tags={"status": "pending"})
    for key, value in {"model": "TestModel", "harness": "TestHarness", "n_items": "2"}.items():
        client.log_param(run.info.run_id, key, value)
    client.log_metric(run.info.run_id, "n_pass", 1)
    client.log_metric(run.info.run_id, "overall", 0.5)

    [row] = service.list_runs()
    assert row["run_id"] == run.info.run_id
    assert row["model"] == "TestModel" and row["harness"] == "TestHarness"
    assert row["n_items"] == 2 and row["n_pass"] == 1
    assert row["overall"] == 0.5
    assert "experiments" in row["ui_url"]
