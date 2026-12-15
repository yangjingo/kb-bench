"""Frozen evidence, authoritative scoring, and evaluation summaries."""

from __future__ import annotations

import io
import json
import secrets
from collections import Counter
from datetime import datetime, timezone
from math import ceil
from statistics import fmean, pstdev
from zipfile import BadZipFile, ZipFile

from pydantic import BaseModel, Field
from sqlalchemy import select

from src.kb_core.bundle import (
    ARTIFACT_MAX_BYTES, ARTIFACT_PATH, ARTIFACT_VERIFIER, BUNDLE_CONTEXT_FIELDS,
    answer_content_digest, json_bytes, manifest_digest, manifest_files,
)
from src.kb_core.identity import digest
from src.kb_core.trace_protocol import CLIENT_TRACE_PATH, trace_attempt, trace_records
from src.kb_core.verifier import evidence_metrics

from .dataset_service import DEMO, audit, bytes_digest as _digest, dataset_record, demo_bank, scoring_rules_digest, trusted_bank
from .evaluation_auth import Principal, fail as _fail, owns
from .evaluation_knowledge import observed_retrieval
from .evaluation_pricing import attempt_costs
from .evaluation_queue import enqueue_publication, record_event
from .evidence_store import EvidenceUnavailable, bundle_duration_ms, read_object, seal_object
from .models import Assessment, AssessmentSet, Evaluation, EvaluationPlan, EvaluationSubmission, EvaluationTrial
from .models import EvidenceUpload, SubmissionArtifact, TrialAttempt

MAX_UPLOAD = 2 * 1024 * 1024
MAX_MANAGED_BUNDLE = 32 * 1024 * 1024
FILE_NAMES = {"config.json", "results.jsonl"}
HASH = r"^[a-f0-9]{64}$"
COMPARABLE = ("dataset_digest", "task_list_digest", "profile", "profile_version", "repeat_count", "budget",
              "environment_protocol", "verifier_digest")


class BundleReference(BaseModel):
    plan_id: str
    manifest_digest: str = Field(pattern=HASH)
    upload_id: str


def _identifier(prefix, key):
    suffix = _digest(f"{prefix}:{key}".encode())[:32] if key else secrets.token_hex(16)
    return prefix + "_" + suffix


def comparison_conditions(snapshot):
    conditions = {key: snapshot.get(key) for key in COMPARABLE}
    if conditions["budget"]:
        conditions["budget"] = {**conditions["budget"], "estimated_cost": None, "estimate_reason": "PRICING_UNAVAILABLE"}
    return conditions


def comparison_differences(base, candidate):
    left, right = comparison_conditions(base), comparison_conditions(candidate)
    differences = [key for key in COMPARABLE if left[key] != right[key]]
    if base.get("repeat_seeds", []) != candidate.get("repeat_seeds", []):
        differences.append("repeat_seeds")
    if (base.get("scoring_rules_digest") and candidate.get("scoring_rules_digest")
            and base["scoring_rules_digest"] != candidate["scoring_rules_digest"]):
        differences.append("scoring_rules_digest")
    return differences


def run_submission(db, evaluation_id):
    return db.scalar(select(EvaluationSubmission).where(EvaluationSubmission.evaluation_id == evaluation_id))


def latest_assessment(db, submission):
    if not submission:
        return None
    return db.scalar(select(AssessmentSet).where(AssessmentSet.submission_id == submission.id)
                     .order_by(AssessmentSet.created_at.desc(), AssessmentSet.id.desc()).limit(1))


def require_active_plan(snapshot):
    artifact = snapshot.get("artifact")
    valid_artifact = artifact == {"version": ARTIFACT_VERIFIER, "path": ARTIFACT_PATH, "max_bytes": ARTIFACT_MAX_BYTES}
    if (not ("judge" in snapshot or valid_artifact and digest(artifact) == snapshot["verifier_digest"])
            or snapshot["visibility"] != "public"):
        _fail(409, "PLAN_RETIRED", "旧计划仅供查询，请使用新的幂等键创建公开评测计划")


def _owned_plan(db, plan_id, principal, *, active=False, write=False):
    row = db.get(EvaluationPlan, plan_id)
    if row is None or not owns(principal, row.snapshot) or write and row.snapshot.get("actor", "local") != principal.actor:
        _fail(404, "PLAN_NOT_FOUND", "未找到评测计划")
    snapshot = row.snapshot
    if snapshot.get("visibility") == "hidden" and not principal.has("dataset:read"):
        _fail(404, "PLAN_NOT_FOUND", "未找到评测计划")
    if active:
        require_active_plan(snapshot)
    expiry = snapshot.get("expires_at")
    if active and expiry and datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):
        _fail(409, "PLAN_EXPIRED", "评测计划已过期")
    return snapshot


def _verified_files(archive: bytes, reference: BundleReference, snapshot, *, limit=MAX_UPLOAD):
    with ZipFile(io.BytesIO(archive)) as bundle:
        files = bundle.infolist()
        names = {file.filename for file in files}
        if (not FILE_NAMES | {"manifest.json"} <= names or len(files) != len(names)
                or len(files) > 256 or sum(file.file_size for file in files) > limit):
            _fail(422, "INVALID_BUNDLE", "证据束文件数量、大小或路径无法通过校验")
        manifest = json.loads(bundle.read("manifest.json"))
        if (manifest["schema_version"] != "bundle/v2" or manifest["plan_id"] != reference.plan_id
                or manifest["dataset_digest"] != snapshot["dataset_digest"]
                or manifest_digest(manifest) != reference.manifest_digest
                or any(field in manifest and manifest[field] != snapshot.get(field) for field in BUNDLE_CONTEXT_FIELDS)):
            _fail(409, "MANIFEST_MISMATCH", "证据束与计划或上传摘要不符")
        entries = manifest_files(manifest)
        paths = {item["path"] for item in entries}
        artifact = snapshot.get("submission_kind") == "artifact"
        if artifact and paths != FILE_NAMES | {ARTIFACT_PATH}:
            _fail(422, "INVALID_ARTIFACT_BUNDLE", "产物证据束需包含计划信息和唯一的 reconciliation.json")
        if paths != names - {"manifest.json"} or not artifact and any(
                not path.startswith("traces/") or not path.endswith((".json", ".jsonl")) for path in paths - FILE_NAMES):
            _fail(422, "INVALID_BUNDLE", "额外文件必须放在 traces 下并列入 manifest")
        if artifact and not 0 < bundle.getinfo(ARTIFACT_PATH).file_size <= ARTIFACT_MAX_BYTES:
            _fail(422, "INVALID_ARTIFACT_SIZE", "产物文件应在 1 到 65536 字节之间")
        for item in entries:
            payload = bundle.read(item["path"])
            if len(payload) != item["size"] or _digest(payload) != item["sha256"]:
                _fail(409, "FILE_DIGEST_MISMATCH", "证据束文件与 manifest 不符")
        config = json.loads(bundle.read("config.json"))
        if config["plan_id"] != reference.plan_id or config["agent_config"] != snapshot["agent_config"]:
            _fail(409, "CONFIG_MISMATCH", "证据束的 AgentConfig 与冻结计划不符")
        trace_data = bundle.read(CLIENT_TRACE_PATH) if CLIENT_TRACE_PATH in paths else None
        artifact_data = bundle.read(ARTIFACT_PATH) if artifact else None
        rows = [json.loads(line) for line in bundle.read("results.jsonl").splitlines() if line.strip()]
        return manifest, rows, trace_data, artifact_data


def archive_submission(db, submission, archive, manifest):
    try:
        digest = seal_object(submission.tenant, archive)
    except EvidenceUnavailable:
        _fail(503, "ARTIFACT_STORE_UNAVAILABLE", "证据原件暂时无法封存")
    record_event(db, submission.id, "archive", digest, source=submission.source, sha256=digest, size=len(archive))
    db.add(SubmissionArtifact(
        submission_id=submission.id, tenant=submission.tenant, sha256=digest,
        size=len(archive), manifest=manifest,
    ))


def load_artifact(artifact):
    try:
        return read_object(artifact.tenant, artifact.sha256, artifact.size)
    except EvidenceUnavailable:
        _fail(503, "ARTIFACT_STORE_UNAVAILABLE", "证据原件不可读或摘要不符")


def _uploaded_archive(db, upload):
    if upload.archive is not None:
        return upload.archive
    artifact = db.get(SubmissionArtifact, upload.assessment["submission_id"]) if upload.assessment else None
    if not artifact:
        _fail(404, "BUNDLE_NOT_FOUND", "未找到已封存的证据束")
    return load_artifact(artifact)


def expected_trials(snapshot):
    tasks = snapshot.get("task_coverage")
    if tasks is None:
        tasks = [task["id"] for task in snapshot["tasks"]]
    return [(task, repeat) for task in tasks for repeat in range(1, snapshot.get("repeat_count", 1) + 1)]


def _frozen_bank(db, snapshot):
    info, registered = dataset_record(db, snapshot["dataset"], _VerifierAccess(snapshot))
    allowed_digests = {info["dataset_digest"]}
    if snapshot["dataset"] == DEMO:
        manifest = registered.manifest if registered else demo_bank()[0]
        allowed_digests.add(manifest["files"][0]["sha256"])
    if snapshot["dataset_digest"] not in allowed_digests:
        _fail(409, "DATASET_DIGEST_MISMATCH", "评测集摘要与计划不一致")
    if (binding := snapshot.get("retrieval_binding")) and binding["corpus_snapshot"] != info.get("knowledge_snapshot"):
        _fail(409, "KNOWLEDGE_DIGEST_MISMATCH", "冻结知识库与计划不一致")
    bank = trusted_bank(db, snapshot["dataset"])
    rules_digest = snapshot.get("scoring_rules_digest")
    if rules_digest and scoring_rules_digest(bank) != rules_digest:
        _fail(409, "SCORING_RULES_DIGEST_MISMATCH", "可信评分规则与评测计划摘要不符")
    return bank


class _VerifierAccess:
    def __init__(self, snapshot):
        self.tenant = snapshot.get("tenant", "local")

    def has(self, scope):
        return scope == "dataset:read"


def _bundle_rows(archive, reference, snapshot, *, limit=MAX_UPLOAD):
    expected = set(expected_trials(snapshot))
    try:
        manifest, rows, trace_data, artifact_data = _verified_files(archive, reference, snapshot, limit=limit)
        trials = {}
        for row in rows:
            trial = (row["task_id"], row["repeat_index"])
            if type(trial[1]) is not int or trial not in expected or trial in trials:
                _fail(422, "INVALID_TRIAL_ID", "证据束出现未知或重复 Trial")
            if (type(row.get("execution_attempt", 1)) is not int or row.get("execution_attempt", 1) < 1
                    or row["status"] not in ("completed", "failed", "cancelled", "infra_error", "timeout",
                                              "budget_exceeded", "invalid_output")
                    or row["status"] == "completed" and not isinstance(row.get("output"), dict)):
                _fail(422, "INVALID_TRIAL", "Trial 状态或输出无效")
            trials[trial] = row
        if "content_digest" in manifest and manifest["content_digest"] != answer_content_digest(rows):
            _fail(409, "CONTENT_DIGEST_MISMATCH", "答卷内容摘要与证据清单不符")
        if artifact_data is not None:
            if len(trials) != 1 or set(trials) != expected:
                _fail(422, "INVALID_ARTIFACT_BUNDLE", "产物必须绑定计划中的唯一 Trial")
            row = next(iter(trials.values()))
            expected_output = {"answer": {"path": ARTIFACT_PATH, "sha256": _digest(artifact_data)}}
            if row["status"] != "completed" or row["output"] != expected_output:
                _fail(422, "ARTIFACT_REFERENCE_MISMATCH", "产物引用与封存文件不符")
            row["artifact_bytes"] = artifact_data
        if trace_data is not None:
            if snapshot["visibility"] != "public" or snapshot["execution_mode"] not in {"local", "external"}:
                _fail(422, "INVALID_TRACE", "客户端 Trace 只适用于公开的本地或外部评测")
            try:
                trace_records(trace_data.splitlines(), {trace_attempt(row) for row in rows})
            except ValueError as error:
                _fail(422, "INVALID_TRACE", f"客户端 Trace 格式或 Trial 对应关系不符（{error}）")
    except (BadZipFile, KeyError, TypeError, ValueError, AttributeError, RuntimeError, RecursionError):
        _fail(422, "INVALID_BUNDLE", "证据束内容或作答格式无法读取")
    return manifest, trials


def artifact_decision(payload, expected):
    def unique_fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON field")
        return result

    try:
        value = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_fields)
        if not isinstance(value, dict):
            raise ValueError("expected a JSON object")
        matches = json_bytes(value, sort_keys=True) == json_bytes(expected, sort_keys=True)
    except (ValueError, RecursionError, UnicodeError):
        return {"pass": False, "reason_code": "INVALID_ARTIFACT_JSON"}
    return {"pass": matches, "reason_code": "MATCH" if matches else "ARTIFACT_MISMATCH"}


def score_trials(snapshot, bank, trials, *, decisions, managed_retrieval=False):
    outcomes = {}
    binding = snapshot.get("retrieval_binding") if managed_retrieval else None
    for key in expected_trials(snapshot):
        row = trials.get(key)
        public, golden, _ = bank[key[0]]
        retrieval_hit = observed_retrieval(binding, row, golden) if binding and row else None
        result = {"pass": False, "score": 0, "reason_code": "MISSING",
                  "rule_version": snapshot["verifier_version"],
                  "evidence_status": "unobserved", "citation_hit": None, "retrieval_hit": retrieval_hit}
        status = row["status"] if row else "missing"
        if status == "completed":
            decision = decisions[key]
            result.update(evidence_metrics(row["output"], golden, retrieval_hit))
            result.update(decision, score=int(decision["pass"]),
                          reason_code=decision.get("reason_code", "MATCH" if decision["pass"] else "WRONG_ANSWER"))
        elif row:
            result["reason_code"] = status.upper()
        outcomes[key] = {**result, "terminal_status": status, "difficulty": public["difficulty"],
                         "question_type": public["question_type"], "format": public.get("format")}
    return outcomes


def _group_summary(outcomes, field):
    groups = {}
    for result in outcomes.values():
        key = result[field]
        if key:
            group = groups.setdefault(key, {"passed": 0, "total": 0})
            group["passed"] += result["pass"]
            group["total"] += 1
    return groups


def score_summary(outcomes, submitted):
    passed, total = sum(result["pass"] for result in outcomes.values()), len(outcomes)
    statuses = Counter(result["terminal_status"] for result in outcomes.values())
    evidence = {"citation": {}, "retrieval": {}}
    for metric in evidence:
        values = [result[f"{metric}_hit"] for result in outcomes.values() if result[f"{metric}_hit"] is not None]
        evidence[metric] = {"hits": sum(values), "observed": len(values), "expected": total,
                            "rate": sum(values) / len(values) if values else None}
    summary = {
        "total": total, "passed": passed, "overall": round(100 * passed / total, 1),
        "coverage": {"submitted": submitted, "expected": total, "rate": submitted / total},
        "complete": submitted == total and not any(statuses[key] for key in ("cancelled", "infra_error", "verifier_error")),
        "terminal_statuses": dict(statuses), "reason_counts": dict(Counter(row["reason_code"] for row in outcomes.values())),
        "by_format": _group_summary(outcomes, "format"), "by_difficulty": _group_summary(outcomes, "difficulty"),
        "by_question_type": _group_summary(outcomes, "question_type"), **evidence,
    }
    rounds = {}
    for (_, repeat_index), outcome in outcomes.items():
        tally = rounds.setdefault(repeat_index, {"passed": 0, "total": 0})
        tally["passed"] += outcome["pass"]
        tally["total"] += 1
    if len(rounds) > 1:
        scores = [100 * tally["passed"] / tally["total"] for _, tally in sorted(rounds.items())]
        summary["repeat_statistics"] = {
            "mean_pct": round(fmean(scores), 3), "stddev_pct": round(pstdev(scores), 3),
            "runs": [{"repeat_index": index, **tally, "overall": round(score, 3)}
                     for (index, tally), score in zip(sorted(rounds.items()), scores)],
        }
    return summary


def store_assessments(db, submission_id, set_id, snapshot, outcomes, summary):
    db.add(AssessmentSet(id=set_id, submission_id=submission_id, verifier_digest=snapshot["verifier_digest"],
                         rules_digest=snapshot.get("scoring_rules_digest") or snapshot["dataset_digest"],
                         summary=summary))
    db.flush()
    db.add_all([Assessment(assessment_set_id=set_id, task_id=task, repeat_index=repeat, outcome=outcome)
                for (task, repeat), outcome in outcomes.items()])


def scoring_inputs(db, submission):
    snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
    upload = db.get(EvidenceUpload, submission.upload_id) if submission.upload_id else None
    artifact = db.get(SubmissionArtifact, submission.id)
    if artifact:
        reference = BundleReference(plan_id=submission.plan_id, upload_id=submission.upload_id or submission.id,
                                    manifest_digest=manifest_digest(artifact.manifest))
        limit = MAX_MANAGED_BUNDLE if submission.source == "managed" else MAX_UPLOAD
        _, trial_rows = _bundle_rows(load_artifact(artifact), reference, snapshot, limit=limit)
    elif upload:
        reference = BundleReference(plan_id=submission.plan_id, upload_id=upload.id,
                                    manifest_digest=upload.request_data["manifest_digest"])
        _, trial_rows = _bundle_rows(_uploaded_archive(db, upload), reference, snapshot)
    else:
        rows = db.query(EvaluationTrial).filter_by(evaluation_id=submission.evaluation_id)
        trial_rows = {(row.task_id, row.repeat_index): row.outcome for row in rows if row.outcome is not None}
    return snapshot, _frozen_bank(db, snapshot), trial_rows


def score_submission(db, submission, set_id, *, decisions, inputs):
    snapshot, bank, trial_rows = inputs
    upload = db.get(EvidenceUpload, submission.upload_id) if submission.upload_id else None
    artifact = db.get(SubmissionArtifact, submission.id)
    outcomes = score_trials(snapshot, bank, trial_rows, decisions=decisions, managed_retrieval=(
        submission.source == "managed" and bool(submission.evaluation_id) and artifact is not None
    ))
    summary = score_summary(outcomes, len(trial_rows))
    if "judge" in snapshot:
        summary["judge"] = snapshot["judge"]
    if submission.evaluation_id is None:
        summary["total_duration_ms"] = bundle_duration_ms(trial_rows.values(), summary["total"])
    store_assessments(db, submission.id, set_id, snapshot, outcomes, summary)
    enqueue_publication(db, "score_export", submission.id, set_id)
    assessment = {"submission_id": submission.id, "assessment_set_id": set_id, "plan_id": submission.plan_id,
                  "status": "scored", "review_status": submission.review_status,
                  "score_source": submission.trust_level, **summary}
    if submission.scoring_status != "scored":
        if upload:
            upload.assessment = assessment
        submission.scoring_status = "scored"
    actor = Principal(submission.tenant, submission.actor, frozenset())
    audit(db, actor, submission.id, "submission.scored", assessment_set_id=set_id)
    return assessment


def attempt_observations(db, evaluation_ids):
    observations = {identifier: [] for identifier in evaluation_ids}
    if observations:
        statement = (select(EvaluationTrial.evaluation_id, TrialAttempt.detail).join(EvaluationTrial)
                     .where(EvaluationTrial.evaluation_id.in_(observations)))
        for identifier, detail in db.execute(statement):
            observations[identifier].append(detail.get("metrics", {}))
    return observations


def summarize_resources(observations, snapshot, passed):
    latency = sorted(row["latency_ms"] for row in observations if "latency_ms" in row)
    inputs = [row["input_tokens"] for row in observations if "input_tokens" in row]
    outputs = [row["output_tokens"] for row in observations if "output_tokens" in row]
    return {
        "latency_ms": {"p50": latency[ceil(len(latency) * 0.50) - 1] if latency else None,
                       "p95": latency[ceil(len(latency) * 0.95) - 1] if latency else None,
                       "observed": len(latency)},
        "tokens": {"input": sum(inputs) if inputs else None, "output": sum(outputs) if outputs else None,
                   "input_observations": len(inputs), "output_observations": len(outputs)},
        "cost": attempt_costs(snapshot.get("pricing"), observations, passed),
        "attempts": len(observations),
    }
