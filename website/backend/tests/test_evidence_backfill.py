"""第二阶段任务 06：旧托管证据补封不依赖执行 Worker。"""

import io
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.evaluation_queue import CERTIFIED_JOBS, EXECUTION_JOBS
from app.evaluation_service import _identifier, expected_trials
from app.evaluation_worker import run_once
from app.evidence_store import managed_bundle, read_object
from app.models import (
    AssessmentSet, DatasetTask, DatasetVersion, Evaluation, EvaluationJob, EvaluationPlan, EvaluationSubmission,
    EvaluationTrial, SubmissionArtifact, TrialAttempt,
)
from app.seal_existing_evidence import backfill_missing_seals
from src.kb_core.identity import digest
from src.kb_core.llm_judge import JUDGE_VERSION, JudgeConfig

BACKEND = Path(__file__).resolve().parents[1]
DATASET = "backfill@one"


@pytest.fixture(autouse=True)
def offline_gateway(monkeypatch):
    monkeypatch.setenv("VERIFY_LM_MODEL", "fixture-judge")
    monkeypatch.setenv("VERIFY_LM_BASE_URL", "https://judge.invalid/v1")
    monkeypatch.setenv("VERIFY_LM_API_KEY", "judge-secret")

    def judge(config, task, answer, golden, rules):
        return {"pass": answer == golden["answer"]}

    monkeypatch.setattr("app.evaluation_worker.judge", judge)


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'backfill.db').as_posix()}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setenv("KB_ARTIFACT_ROOT", str(tmp_path / "objects"))
    return engine, sessions


def _snapshot(plan_id, *, tasks=("t-1",)):
    binding = JudgeConfig.from_env().binding()
    return {
        "plan_id": plan_id, "dataset": DATASET, "profile": "full", "profile_version": "knowledge/1",
        "dataset_digest": "a" * 64, "task_list_digest": "b" * 64,
        "repeat_count": 1, "repeat_seeds": [], "budget": None, "expected_trials": len(tasks),
        "environment_protocol": "managed", "visibility": "public",
        "execution_mode": "managed", "judge": binding,
        "verifier_digest": digest(binding), "verifier_version": JUDGE_VERSION,
        "agent_config_id": "cfg_1",
        "agent_config": {"model": {"name": "Legacy", "snapshot": "legacy-1"},
                         "harness": {"name": "Pi", "revision": "1.0"}},
        "tasks": [{"id": task_id} for task_id in tasks],
        "tenant": "local", "actor": "legacy",
    }


def _seed_dataset(db, tasks=("t-1",)):
    if db.get(DatasetVersion, DATASET) is None:
        db.add(DatasetVersion(id=DATASET, track="backfill", version="one", tenant="local",
                              visibility="public", source_revision="fixture", status="frozen",
                              manifest={"task_count": len(tasks), "manifest_digest": "a" * 64}, profile_config={}))
    for position, task_id in enumerate(tasks, start=1):
        if db.get(DatasetTask, (DATASET, task_id)) is None:
            db.add(DatasetTask(dataset_id=DATASET, task_id=task_id, position=position,
                               public={"id": task_id, "status": "ACCEPTED", "question": "Q", "difficulty": "L1",
                                       "question_type": "fact", "format": "single",
                                       "options": [{"label": "A", "text": "甲"}]},
                               golden={"answer": "A"}, rules={"kind": "exact_match"}))


def _seed_legacy_run(sessions, *, status="completed", key=None, tasks=("t-1",), reverse=False, snapshot=None,
                     trial_keys=None):
    run_id = f"eval_legacy_{key or status}"
    plan_id = f"plan_legacy_{key or status}"
    snapshot = snapshot or _snapshot(plan_id, tasks=tasks)
    with sessions.begin() as db:
        _seed_dataset(db, tasks)
        db.add(EvaluationPlan(id=plan_id, request_digest="e" * 64, snapshot=snapshot))
        db.add(Evaluation(id=run_id, plan_id=plan_id, tenant="local", actor="legacy", status=status))
        rows = []
        for task_id, repeat in trial_keys or expected_trials(snapshot):
            trial_id = _identifier("trial", digest([run_id, task_id, repeat]))
            outcome = {"task_id": task_id, "repeat_index": repeat, "status": "completed",
                       "execution_attempt": 1, "output": {"answer": "A"}}
            rows.append(EvaluationTrial(id=trial_id, evaluation_id=run_id, task_id=task_id, repeat_index=repeat,
                                        outcome=outcome))
        trial_ids = [row.id for row in rows]
        if reverse:
            rows.reverse()
        db.add_all(rows)
        if trial_ids:
            db.flush()
            db.add(TrialAttempt(trial_id=trial_ids[0], attempt=1, status="completed",
                                detail={"reason_code": "RESPONSE_RECEIVED"}))
    return run_id, plan_id, snapshot


def test_completed_legacy_run_is_sealed_and_scored_without_execute_worker(store):
    engine, sessions = store
    run_id, plan_id, snapshot = _seed_legacy_run(sessions)
    submission_id = _identifier("sub", run_id)

    assert backfill_missing_seals(sessions) == 1
    assert run_once("score", session_factory=sessions)
    with sessions() as db:
        submission = db.get(EvaluationSubmission, submission_id)
        assert submission is not None and submission.scoring_status == "scored"
        assert submission.trust_level == "managed" and submission.source == "managed"
        artifact = db.get(SubmissionArtifact, submission_id)
        assert artifact is not None, "证据必须已封存"
        assert artifact.sha256 == sha256(read_object("local", artifact.sha256, artifact.size)).hexdigest()
        sets = db.scalars(select(AssessmentSet).where(AssessmentSet.submission_id == submission_id)).all()
        assert len(sets) == 1, "补封评分应生成一条评分版本"
        assert sets[0].summary["overall"] == 100.0 and sets[0].summary["total"] == 1
        jobs = db.query(EvaluationJob).all()
    assert all(job.kind not in EXECUTION_JOBS + CERTIFIED_JOBS for job in jobs), "补封不得产生执行作业"


def test_backfill_is_idempotent_and_skips_cancelled(store):
    engine, sessions = store
    _seed_legacy_run(sessions)
    _seed_legacy_run(sessions, status="cancelled")
    _seed_legacy_run(sessions, status="cancel_requested")
    assert backfill_missing_seals(sessions) == 1, "取消的运行不补封"
    with sessions() as db:
        assert db.get(EvaluationSubmission, _identifier("sub", "eval_legacy_cancelled")) is None
        assert db.get(EvaluationSubmission, _identifier("sub", "eval_legacy_cancel_requested")) is None
        artifact = db.get(SubmissionArtifact, _identifier("sub", "eval_legacy_completed"))
        before = artifact.sha256
    assert backfill_missing_seals(sessions) == 0, "已封存记录不得重复补封"
    with sessions() as db:
        assert len(db.scalars(select(SubmissionArtifact)).all()) == 1
        assert db.get(SubmissionArtifact, _identifier("sub", "eval_legacy_completed")).sha256 == before


def test_sealing_keeps_frozen_trial_order_size_limit_and_digest(store):
    engine, sessions = store
    run_id, plan_id, snapshot = _seed_legacy_run(sessions, tasks=("t-1", "t-2"), reverse=True)
    # 数据库中的 Trial 顺序与冻结计划相反；封存必须回到计划顺序。
    assert backfill_missing_seals(sessions) == 1
    submission_id = _identifier("sub", run_id)
    with sessions() as db:
        artifact = db.get(SubmissionArtifact, submission_id)
        manifest = artifact.manifest
        archive = read_object("local", artifact.sha256, artifact.size)
        plan_snapshot = db.get(EvaluationPlan, plan_id).snapshot
        trials = db.scalars(select(EvaluationTrial).where(EvaluationTrial.evaluation_id == run_id)).all()
        trace_rows = [{"task_id": "t-1", "repeat_index": 1, "execution_attempt": 1, "status": "completed",
                       "detail": {"reason_code": "RESPONSE_RECEIVED"}}]
        expected_archive, expected_manifest = managed_bundle(
            plan_snapshot, [trial.outcome for trial in sorted(trials, key=lambda t: t.task_id)], trace_rows)
    assert manifest == expected_manifest
    assert artifact.sha256 == sha256(expected_archive).hexdigest()
    assert sum(item["size"] for item in manifest["files"]) <= 32 * 1024 * 1024
    with ZipFile(io.BytesIO(archive)) as bundle:
        rows = [__import__("json").loads(line) for line in bundle.read("results.jsonl").splitlines()]
    assert [(row["task_id"], row["repeat_index"]) for row in rows] == [("t-1", 1), ("t-2", 1)]


def test_malformed_input_is_reported_per_record_and_other_runs_continue(store, caplog):
    engine, sessions = store
    bad_snapshot = _snapshot("plan_legacy_broken", tasks=("t-1",))
    bad_snapshot.pop("tasks")
    bad_snapshot.pop("expected_trials", None)
    _seed_legacy_run(sessions, key="broken", snapshot=bad_snapshot, trial_keys=[("t-1", 1)])
    _seed_legacy_run(sessions, key="good")
    with caplog.at_level("WARNING", logger="app.seal_existing_evidence"):
        assert backfill_missing_seals(sessions) == 1
    assert "eval_legacy_broken" in caplog.text
    with sessions() as db:
        assert db.get(EvaluationSubmission, _identifier("sub", "eval_legacy_broken")) is None
        assert db.get(EvaluationSubmission, _identifier("sub", "eval_legacy_good")) is not None
        broken = db.get(Evaluation, "eval_legacy_broken")
        assert broken is not None and broken.status == "completed"
        assert db.get(SubmissionArtifact, _identifier("sub", "eval_legacy_broken")) is None


def test_retrieval_plan_is_not_sealed_or_scored(store):
    engine, sessions = store
    snapshot = _snapshot("plan_legacy_retrieval")
    snapshot["retrieval_binding"] = {"kind": "knowledge", "snapshot": "old"}
    run_id, _, _ = _seed_legacy_run(sessions, key="retrieval", snapshot=snapshot)
    assert backfill_missing_seals(sessions) == 0
    with sessions() as db:
        assert db.get(EvaluationSubmission, _identifier("sub", run_id)) is None


def test_seal_module_loads_without_execute_worker_or_harness():
    code = (
        "import sys\n"
        "import app.seal_existing_evidence\n"
        "loaded = sorted(n for n in sys.modules if n == 'app.evaluation_worker' or n.startswith('src.harness'))\n"
        "print(','.join(loaded))\n"
        "raise SystemExit(1 if loaded else 0)\n"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(BACKEND.parents[1]), os.environ.get("PYTHONPATH", "")]).strip(os.pathsep)}
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
