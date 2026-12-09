"""MLflow 提交 run：log → list 往返（tmp 跟踪库，不污染真实 mlflow.db）。"""

import importlib


def test_log_and_list_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}")
    monkeypatch.setenv("MLFLOW_EXPERIMENT_WEB", "test-web")
    from app.services import mlflow_service as ms

    importlib.reload(ms)  # 让模块级常量吃进 tmp 环境

    run = ms.log_submission(
        sub_id="testmodel__testharness",
        model="TestModel",
        harness="TestHarness",
        evalset_version="demo950",
        config="pytest",
        note="单测",
        status="pending",
        overall=0.5,
        retrieval_hit=0.5,
        results=[
            {"id": "q1", "pass": True, "retrieval_hit": False, "difficulty": "L1", "question_type": "fact"},
            {"id": "q2", "pass": False, "difficulty": "L1", "question_type": "fact"},
        ],
        bank=[{"id": "q1", "q": "题面一", "ref": "答案一", "metric": "key_match"}],
    )
    assert run["run_id"]

    runs = ms.list_runs()
    assert len(runs) == 1
    top = runs[0]
    assert top["model"] == "TestModel" and top["harness"] == "TestHarness"
    assert top["n_items"] == 2 and top["n_pass"] == 1
    assert top["overall"] == 0.5
    assert "experiments" in top["ui_url"]
