"""第二阶段任务 07：答卷与产物证据共用一次校验，服务端各边界重新核对。"""

import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from zipfile import ZipFile

import pytest
from fastapi import HTTPException

from app.dataset_import import sync_dataset_directory
from app.evaluation_auth import Principal
from app.evaluation_service import BundleReference, verify_bundle
from app.evaluation_worker import run_once
from src.kb_core.bundle import ARTIFACT_MAX_BYTES, ARTIFACT_PATH, manifest_digest
from src.kb_core.llm_judge import JUDGE_VERSION
from tests.test_evaluation_api import (
    _plan, _pi_config, _publish, _task, _upload, evaluation_store, offline_gateway,
)

def _rows(plan, *, limit=None, client_pass=False):
    rows = []
    for task in plan["tasks"][:limit]:
        index = task["id"].split("-")[-1]
        rows.append({
            "task_id": task["id"], "repeat_index": 1, "execution_attempt": 1, "status": "completed",
            "output": {"answer": f"answer-{index}"},
            **({"client_assessment": {"pass": True}, "score": 100} if client_pass else {}),
        })
    return rows


def _trace_rows():
    start = datetime.now(timezone.utc)
    step = {"kind": "model_request", "status": "ok", "started_at": start.isoformat(),
            "ended_at": (start + timedelta(milliseconds=50)).isoformat(),
            "inputs": {"prompt": "question as sent"}, "outputs": {"text": "answer-1"}}
    return [{"schema_version": "kb-client-trace/1", "task_id": "t-1", "repeat_index": 1,
             "execution_attempt": 1, "steps": [step]}]


def _artifact_dataset(tmp_path, sessions):
    task = "stock-ledger-replay"
    schema = {"type": "object", "properties": {"balances": {"type": "array", "items": {"type": "integer"}}},
              "required": ["balances"], "additionalProperties": False}
    expected_file = f"private/tasks/{task}/expected.json"
    task_dir = f"public/tasks/{task}"
    expected = {"balances": [5, 3]}
    files = {
        "public/instruction.md": b"# Terminal pilot\n",
        "public/examples/reconciliation.json": b'{"balances":[0]}',
        "public/evalset.jsonl": json.dumps({"id": task, "question": "Reconcile inventory.", "difficulty": "L2",
                                            "question_type": "data_processing", "format": "structured",
                                            "output_schema": schema}).encode(),
        f"{task_dir}/schema.json": json.dumps(schema).encode(),
        f"{task_dir}/submission.json": json.dumps({"task_id": task, "kind": "artifact", "output": {
            "path": ARTIFACT_PATH, "media_type": "application/json", "max_bytes": ARTIFACT_MAX_BYTES,
            "schema": "schema.json",
        }}).encode(),
        "private/grading.jsonl": json.dumps({"id": task, "artifact": ARTIFACT_PATH, "expected": expected_file}).encode(),
        expected_file: json.dumps(expected).encode(),
    }
    root = tmp_path / "datasets"
    package = root / "terminal2.0"
    for name, content in files.items():
        path = package / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (package / "manifest.json").write_text(json.dumps({
        "schema_version": "dataset_directory/v1", "track": "terminal-v2", "version": "pilot-1",
        "visibility": "public", "source_revision": "fixture", "submission_kind": "artifact", "task_count": 1,
        "files": [{"path": name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                  for name, raw in files.items()],
    }), encoding="utf-8")
    with sessions() as db:
        [entry] = sync_dataset_directory(db, Principal("a", "owner", frozenset({"dataset:publish"})), root)
        assert entry.status == "imported", entry.message
    return "terminal-v2@pilot-1", task, json.dumps(expected).encode()


def _assert_each_boundary_unpacks_once(client, auth, sessions, plan, reference, *, verifier_version):
    # 直接替换模块属性并在结尾恢复，统计每个验证边界的 ZipFile 打开次数。
    import app.evaluation_service as service

    real = service.ZipFile
    count = 0

    class Counting(real):
        def __init__(inner, *args, **kwargs):
            nonlocal count
            count += 1
            super().__init__(*args, **kwargs)

    service.ZipFile = Counting
    try:
        validated = client.post("/api/v2/submissions/validate", headers=auth, json=reference)
        assert validated.status_code == 200, validated.text
        assert validated.json()["valid"] is True
        assert count == 1, "上传校验只解包一次"
        submitted = client.post("/api/v2/submissions", headers=auth, json=reference)
        assert submitted.status_code == 202, submitted.text
        assert count == 2, "封存边界重新核对摘要且只解包一次"
        assert run_once("score", session_factory=sessions)
        assert count == 3, "首次评分重新核对摘要且只解包一次"
        path = f"/api/v2/submissions/{submitted.json()['submission_id']}"
        rescored = client.post(path + "/rescore", headers=auth, json={"verifier_version": verifier_version})
        assert rescored.status_code == 202, rescored.text
        assert run_once("score", session_factory=sessions)
        assert count == 4, "显式重评重新核对摘要且只解包一次"
        assert len(client.get(path, headers=auth).json()["summary"]) > 0
    finally:
        service.ZipFile = real


def test_answer_bundle_unpacks_once_per_boundary(evaluation_store, monkeypatch):
    client, auth, sessions = evaluation_store
    _publish(client, auth, "fixture", [_task(0), _task(1)])
    plan = _plan(client, auth, "fixture@fixture")
    reference = _upload(client, auth, plan, _rows(plan, client_pass=True))
    _assert_each_boundary_unpacks_once(client, auth, sessions, plan, reference, verifier_version=JUDGE_VERSION)


def test_trace_bundle_unpacks_once_per_boundary(evaluation_store, monkeypatch):
    client, auth, sessions = evaluation_store
    _publish(client, auth, "observed-trial", [_task(1)])
    plan = _plan(client, auth, "observed-trial@fixture")
    reference = _upload(client, auth, plan, _rows(plan), traces=_trace_rows())
    _assert_each_boundary_unpacks_once(client, auth, sessions, plan, reference, verifier_version=JUDGE_VERSION)


def test_artifact_bundle_unpacks_once_per_boundary(evaluation_store, tmp_path, monkeypatch):
    client, auth, sessions = evaluation_store
    dataset, task, artifact = _artifact_dataset(tmp_path, sessions)
    plan = _plan(client, auth, dataset)
    row = {"task_id": task, "repeat_index": 1, "execution_attempt": 1, "status": "completed",
           "output": {"answer": {"path": ARTIFACT_PATH, "sha256": hashlib.sha256(artifact).hexdigest()}}}
    reference = _upload(client, auth, plan, [row], artifact=artifact)
    def offline(*_):
        pytest.fail("artifact scoring must not call the online judge")

    monkeypatch.setattr("app.evaluation_worker.active_config", offline)
    _assert_each_boundary_unpacks_once(client, auth, sessions, plan, reference, verifier_version="artifact-json/1")


def _zip(files, *, extra_entries=()):
    raw = io.BytesIO()
    with ZipFile(raw, "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
        for name, data in extra_entries:
            bundle.writestr(name, data)
    return raw.getvalue()


def _valid_bundle(plan, rows, *, traces=None, artifact=None):
    identity = {"plan_id": plan["plan_id"], "agent_config": plan["agent_config"]}
    files = {"config.json": json.dumps(identity).encode(),
             "results.jsonl": "".join(json.dumps(row) + "\n" for row in rows).encode()}
    if traces is not None:
        files["traces/client.jsonl"] = "".join(json.dumps(row) + "\n" for row in traces).encode()
    if artifact is not None:
        files[ARTIFACT_PATH] = artifact
    manifest = {"schema_version": "bundle/v2", "plan_id": plan["plan_id"], "dataset_digest": plan["dataset_digest"],
                "files": [{"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                          for name, data in files.items()]}
    archive = _zip({"manifest.json": json.dumps(manifest), **files})
    reference = BundleReference(plan_id=plan["plan_id"], upload_id="upload_fixture",
                                manifest_digest=manifest_digest(manifest))
    return archive, reference


def _error_code(call):
    with pytest.raises(HTTPException) as error:
        call()
    return error.value.status_code, error.value.detail["code"]


def test_evidence_exception_matrix_rejects_bad_bundles(evaluation_store):
    client, auth, sessions = evaluation_store
    _publish(client, auth, "fixture", [_task(0), _task(1)])
    plan = _plan(client, auth, "fixture@fixture")
    rows = _rows(plan)

    archive, reference = _valid_bundle(plan, rows)
    assert verify_bundle(archive, reference, plan).trials.keys() == {("t-0", 1), ("t-1", 1)}

    # 文件摘要 / 大小不符
    files = {"config.json": json.dumps({"plan_id": plan["plan_id"], "agent_config": plan["agent_config"]}).encode(),
             "results.jsonl": "".join(json.dumps(row) + "\n" for row in rows).encode()}
    manifest = {"schema_version": "bundle/v2", "plan_id": plan["plan_id"], "dataset_digest": plan["dataset_digest"],
                "files": [{"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                          for name, data in files.items()]}
    bad_files = {**files, "results.jsonl": files["results.jsonl"] + b"\n"}
    archive, reference = _valid_bundle(plan, rows)
    archive = _zip({"manifest.json": json.dumps(manifest), **bad_files})
    assert _error_code(lambda: verify_bundle(archive, reference, plan)) == (409, "FILE_DIGEST_MISMATCH")

    # ZIP 重复路径
    archive = _zip({"manifest.json": json.dumps(manifest), **files},
                   extra_entries=[("results.jsonl", files["results.jsonl"])])
    assert _error_code(lambda: verify_bundle(archive, reference, plan)) == (422, "INVALID_BUNDLE")

    # manifest 重复路径
    duplicate_manifest = {**manifest, "files": [*manifest["files"], manifest["files"][0]]}
    archive = _zip({"manifest.json": json.dumps(duplicate_manifest), **files})
    duplicate_ref = BundleReference(plan_id=plan["plan_id"], upload_id="upload_fixture",
                                    manifest_digest=manifest_digest(duplicate_manifest))
    assert _error_code(lambda: verify_bundle(archive, duplicate_ref, plan)) == (422, "INVALID_BUNDLE")

    # 重复 Trial
    duplicate_rows = [rows[0], rows[0]]
    archive, reference = _valid_bundle(plan, duplicate_rows)
    assert _error_code(lambda: verify_bundle(archive, reference, plan)) == (422, "INVALID_TRIAL_ID")

    # 未知 Trial
    unknown = [{**rows[0], "task_id": "t-unknown"}]
    archive, reference = _valid_bundle(plan, unknown)
    assert _error_code(lambda: verify_bundle(archive, reference, plan)) == (422, "INVALID_TRIAL_ID")

    # manifest 与计划摘要不一致
    archive, reference = _valid_bundle(plan, rows)
    tampered = {**manifest, "dataset_digest": "0" * 64}
    archive = _zip({"manifest.json": json.dumps(tampered), **files})
    assert _error_code(lambda: verify_bundle(archive, reference, plan)) == (409, "MANIFEST_MISMATCH")


def test_missing_trials_stay_in_denominator_and_client_scores_are_ignored(evaluation_store):
    client, auth, sessions = evaluation_store
    _publish(client, auth, "fixture", [_task(0), _task(1), _task(2)])
    plan = _plan(client, auth, "fixture@fixture")
    rows = _rows(plan, limit=2, client_pass=True)
    rows[0]["output"]["answer"] = "deliberately-wrong"
    reference = _upload(client, auth, plan, rows)
    submitted = client.post("/api/v2/submissions", headers=auth, json=reference)
    assert submitted.status_code == 202, submitted.text
    assert run_once("score", session_factory=sessions)
    path = f"/api/v2/submissions/{submitted.json()['submission_id']}"
    result = client.get(path, headers=auth).json()
    assert result["summary"]["total"] == 3, "缺交的 Trial 仍计入计划分母"
    assert result["summary"]["coverage"] == {"submitted": 2, "expected": 3, "rate": 2 / 3}
    assert result["summary"]["passed"] == 1
    assert result["summary"]["reason_counts"]["MISSING"] == 1
    assert result["summary"]["reason_counts"]["WRONG_ANSWER"] == 1

    # 跨租户引用上传槽被拒绝
    other = {"Authorization": "Bearer other-tenant"}
    denied = client.post("/api/v2/submissions/validate", headers=other, json=reference)
    assert denied.status_code == 404 and denied.json()["error"]["code"] in {"PLAN_NOT_FOUND", "BUNDLE_NOT_FOUND"}
    denied = client.post("/api/v2/submissions", headers=other, json=reference)
    assert denied.status_code == 404 and denied.json()["error"]["code"] in {"PLAN_NOT_FOUND", "BUNDLE_NOT_FOUND"}

    # 公开访问不泄露私有参考答案；错误信息也不带标准答案
    anonymous = client.get(path)
    assert anonymous.status_code == 401
    assert "answer-0" not in result["summary"].__repr__()
    invalid_rows = [{**rows[0], "task_id": "t-private"}]
    archive, bad_ref = _valid_bundle(plan, invalid_rows)
    try:
        verify_bundle(archive, bad_ref, plan)
    except HTTPException as error:
        assert "answer-" not in json.dumps(error.detail, ensure_ascii=False)
    else:
        raise AssertionError("未知 Trial 应被拒绝")
