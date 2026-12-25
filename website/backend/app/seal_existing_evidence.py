"""Backfill historical sealed evidence without loading execution workers or runners."""

from __future__ import annotations

import argparse
import logging

from sqlalchemy import select

from .db import SessionLocal
from .evaluation_queue import SCORING_JOBS, enqueue
from .evaluation_service import (
    MAX_MANAGED_BUNDLE, BundleReference, _identifier, archive_submission, expected_trials, verify_bundle,
)
from .evidence_store import managed_bundle
from .models import (
    Evaluation, EvaluationPlan, EvaluationSubmission, EvaluationTrial, EvidenceUpload, SubmissionArtifact, TrialAttempt,
)


log = logging.getLogger(__name__)


def _ordered_trials(db, snapshot, evaluation_id):
    """历史证据按冻结计划的 Trial 顺序封存，与旧执行 Worker 保持一致。"""
    rows = {(trial.task_id, trial.repeat_index): trial for trial in db.scalars(
        select(EvaluationTrial).where(EvaluationTrial.evaluation_id == evaluation_id)
    )}
    return [rows[key] for key in expected_trials(snapshot) if key in rows]


def archive_managed_run(db, submission, snapshot=None):
    evaluation_id = submission.evaluation_id
    if snapshot is None:
        snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
    trials = _ordered_trials(db, snapshot, evaluation_id)
    attempts_by_trial = {}
    for attempt in db.scalars(
        select(TrialAttempt).join(EvaluationTrial).where(EvaluationTrial.evaluation_id == evaluation_id)
        .order_by(TrialAttempt.attempt)
    ):
        attempts_by_trial.setdefault(attempt.trial_id, []).append(attempt)
    trace_rows = [{"task_id": trial.task_id, "repeat_index": trial.repeat_index, "execution_attempt": attempt.attempt,
                   "status": attempt.status, "detail": attempt.detail}
                  for trial in trials for attempt in attempts_by_trial.get(trial.id, ())]
    archive, manifest = managed_bundle(snapshot, [trial.outcome for trial in trials if trial.outcome], trace_rows)
    if sum(entry["size"] for entry in manifest["files"]) > MAX_MANAGED_BUNDLE:
        raise ValueError("managed evidence bundle exceeds the size limit")
    archive_submission(db, submission, archive, manifest)


def _managed_submission(db, run):
    """把一条旧托管运行落成封存提交并排队评分；旧检索计划保持只读。"""
    submission_id = _identifier("sub", run.id)
    submission = db.get(EvaluationSubmission, submission_id)
    if submission is not None:
        return submission
    snapshot = db.get(EvaluationPlan, run.plan_id).snapshot
    if snapshot.get("retrieval_binding"):
        return None
    submission = EvaluationSubmission(id=submission_id, evaluation_id=run.id, plan_id=run.plan_id,
                                      tenant=run.tenant, actor=run.actor, source="managed", trust_level="managed")
    db.add(submission)
    db.flush()
    archive_managed_run(db, submission, snapshot)
    enqueue(db, SCORING_JOBS[0], submission_id)
    return submission


def backfill_missing_seals(session_factory=SessionLocal, limit: int = 50) -> int:
    """补封已完成/失败但缺少封存提交的旧托管记录，不再依赖执行 Worker。

    只扫描 ``completed``/``failed`` 的旧运行；取消或取消中的运行不补封。
    每条运行使用独立保存点：缺失或损坏的输入只回滚该条并留下告警，不改变已有
    证据，也不中断其余记录的补封。返回实际新增的封存提交数量。
    """
    sealed = 0
    with session_factory() as db:
        runs = db.scalars(select(Evaluation).where(
            Evaluation.status.in_(("completed", "failed")),
            ~select(EvaluationSubmission.id).where(
                EvaluationSubmission.evaluation_id == Evaluation.id).exists(),
        ).order_by(Evaluation.created_at, Evaluation.id).limit(limit))
        for run in runs:
            try:
                with db.begin_nested():
                    if _managed_submission(db, run) is not None:
                        sealed += 1
            except Exception as exc:  # 单条坏输入不得拖垮整批历史记录
                log.warning("补封 %s 失败 (%s: %s)", run.id, type(exc).__name__, exc)
        db.commit()
    return sealed


def backfill(db):
    exists = select(SubmissionArtifact.submission_id).where(
        SubmissionArtifact.submission_id == EvaluationSubmission.id,
    ).exists()
    submissions = db.scalars(
        select(EvaluationSubmission).where(~exists, EvaluationSubmission.scoring_status == "scored")
        .order_by(EvaluationSubmission.id)
    )
    totals = {"managed": 0, "artifact": 0, "unavailable": 0, "invalid": 0}
    for submission in submissions:
        try:
            with db.begin_nested():
                if submission.evaluation_id:
                    archive_managed_run(db, submission)
                    totals["managed"] += 1
                elif submission.upload_id:
                    upload = db.get(EvidenceUpload, submission.upload_id)
                    if upload is None or upload.archive is None:
                        totals["unavailable"] += 1
                        log.warning("补封 %s 缺少可读的已上传证据", submission.id)
                        continue
                    snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
                    reference = BundleReference(plan_id=submission.plan_id, upload_id=upload.id,
                                                manifest_digest=upload.request_data["manifest_digest"])
                    manifest = verify_bundle(upload.archive, reference, snapshot).manifest
                    archive_submission(db, submission, upload.archive, manifest)
                    totals["artifact"] += 1
        except Exception as exc:  # 损坏的旧证据逐条报错，保留原数据
            totals["invalid"] += 1
            log.warning("补封 %s 失败 (%s: %s)", submission.id, type(exc).__name__, exc)
    return totals


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--missing-seals", action="store_true",
                        help="同时扫描已完成/失败但没有封存提交的旧托管运行")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with SessionLocal.begin() as db:
        totals = backfill(db)
    if args.missing_seals:
        totals["missing_seals"] = backfill_missing_seals()
    print(totals)
    return totals


if __name__ == "__main__":
    main()
