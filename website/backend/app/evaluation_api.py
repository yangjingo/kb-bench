"""Frozen Demo950 plans, evidence validation, and score projection."""

from __future__ import annotations

import io
import json
import os
import secrets
from collections import Counter
from datetime import datetime, timedelta, timezone
from statistics import fmean, pstdev
from typing import Literal
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.bench_cli.artifacts import BUNDLE_CONTEXT_FIELDS, QUERY_FIELDS, answer_content_digest, manifest_digest, manifest_files
from src.bench_cli.certified_runner import certified_binding
from src.bench_cli.subprocess_runner import binding_for
from src.kb_core.certification import has_certified_proof
from src.kb_core.identity import agent_identity, digest, public_config
from src.kb_core.trace_protocol import CLIENT_TRACE_PATH, trace_attempt, trace_records
from src.kb_core.verifier import RULE_DIGEST, RULE_VERSION, verify
from src.bench_cli.transport import CliError

from .api import _content, _invalidate
from .datasets_api import (
    DEMO, accepted_task_ids, audit, bytes_digest as _digest, dataset_record, demo_bank, public_tasks,
    scoring_rules_digest, trusted_bank,
)
from .db import get_db
from .evaluation_admission import QUEUE_LIMIT_RESPONSE, lock_admission, require_queue_capacity
from .evaluation_auth import Principal, authenticate, fail as _fail, operation_id, owns, require
from .evaluation_knowledge import observed_retrieval, retrieval_binding
from .evaluation_pricing import estimated_cost, plan_pricing
from .evaluation_queue import SCORING_JOBS, enqueue
from .evidence_store import EvidenceUnavailable, bundle_duration_ms, read_object, seal_object
from .models import (
    Assessment, AssessmentSet, Content, Evaluation, EvaluationPlan, EvaluationRequestKey, EvaluationSubmission, EvidenceUpload,
    EvaluationTrial, RegisteredAgentConfig, Submission, SubmissionArtifact,
)
from .schemas import ResultItem, SubmissionIn
from .services.aggregation import aggregate_results
from .submission_quota import consume_submission_slot

router = APIRouter(prefix="/api/v2", generate_unique_id_function=operation_id)
MAX_UPLOAD = 2 * 1024 * 1024
MAX_MANAGED_BUNDLE = 32 * 1024 * 1024
FILE_NAMES = {"config.json", "results.jsonl"}
HASH = r"^[a-f0-9]{64}$"


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(min_length=1, max_length=120)
    provider: str = Field(min_length=1)
    snapshot: str = Field(min_length=1, max_length=120)


class HarnessConfig(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(min_length=1, max_length=120)
    revision: str = Field(min_length=1, max_length=70)
    adapter: str = Field(min_length=1, max_length=70)


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["agent_config/v2"]
    model: ModelConfig
    harness: HarnessConfig


class PlanRequest(BaseModel):
    dataset: str
    profile: Literal["smoke", "capability", "regression", "full", "certified"]
    execution_mode: Literal["local", "managed", "external"]
    agent_config: AgentConfig
    filters: dict[str, str | list[str]] = Field(default_factory=dict, max_length=3)
    dry_run: bool = False
    baseline_evaluation_id: str | None = Field(default=None, min_length=1, max_length=64)
    repeat_count: int | None = Field(default=None, strict=True, ge=1, le=20)
    seed: int | None = Field(default=None, strict=True, ge=0, le=2**31 - 20)


class UploadRequest(BaseModel):
    plan_id: str
    manifest_digest: str = Field(pattern=HASH)
    size: int = Field(gt=0, le=MAX_UPLOAD)
    sha256: str = Field(pattern=HASH)
    content_type: Literal["application/zip"]


class BundleReference(BaseModel):
    plan_id: str
    manifest_digest: str = Field(pattern=HASH)
    upload_id: str


def _identifier(prefix, key):
    suffix = _digest(f"{prefix}:{key}".encode())[:32] if key else secrets.token_hex(16)
    return prefix + "_" + suffix


def _insert(db, model, row):
    saved = db.get(model, row.id)
    if saved is None:
        db.add(row)
        try:
            db.commit()
            return row
        except IntegrityError:
            db.rollback()
            saved = db.get(model, row.id)
            if saved is None:
                raise
    return saved


PLAN_TTL = timedelta(days=7)
PROFILE_VERSION = "knowledge/1"
SENSITIVE_CONFIG = {"api_key", "token", "password", "secret", "authorization", "cookie"}
COMPARABLE = ("dataset_digest", "task_list_digest", "profile", "profile_version", "repeat_count", "budget",
              "environment_protocol", "verifier_digest")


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


def _freeze_regression_baseline(db, principal, identifier, snapshot):
    base = db.get(Evaluation, identifier)
    if not base or not owns(principal, {"tenant": base.tenant, "actor": base.actor}):
        _fail(404, "EVALUATION_NOT_FOUND", "未找到该评测")
    baseline_plan = db.get(EvaluationPlan, base.plan_id).snapshot
    if baseline_plan["visibility"] == "hidden" and not principal.has("dataset:read"):
        _fail(404, "EVALUATION_NOT_FOUND", "未找到该评测")
    submission = run_submission(db, base.id)
    score = latest_assessment(db, submission)
    if not score or base.status != "completed" or not score.summary["complete"]:
        _fail(409, "REGRESSION_BASELINE_INCOMPLETE", "回归基线需要已完成且覆盖完整的评分")
    if (comparison_differences(baseline_plan, snapshot) or score.verifier_digest != snapshot["verifier_digest"]
            or score.rules_digest != snapshot["scoring_rules_digest"]):
        _fail(409, "REGRESSION_BASELINE_INCOMPATIBLE", "基线与回归计划的任务、预算、环境或评分口径不同")
    return {"evaluation_id": base.id, "assessment_set_id": score.id}


def _validate_config(config):
    if isinstance(config, list):
        for value in config:
            _validate_config(value)
    if isinstance(config, dict):
        if any(key.casefold().replace("-", "_") in SENSITIVE_CONFIG for key in config):
            _fail(422, "CONFIG_CONTAINS_CREDENTIAL", "配置必须使用凭据引用")
        for value in config.values():
            _validate_config(value)


def _select_tasks(tasks, profile, filters, config):
    if profile == "smoke":
        return tasks[:config["smoke_count"]]
    if profile == "regression":
        by_id = {task["id"]: task for task in tasks}
        return [by_id[task_id] for task_id in config["regression_tasks"]]
    if profile == "capability":
        selections = {name: [value] if isinstance(value, str) else value for name, value in filters.items()}
        return [task for task in tasks if all(task.get(name) in values for name, values in selections.items())]
    return tasks


def _plan_view(snapshot):
    private = {"actor", "tenant", "task_coverage"}
    return {key: value for key, value in snapshot.items() if key not in private}


def _owned_plan(db, plan_id, principal, *, active=False, write=False):
    row = db.get(EvaluationPlan, plan_id)
    if row is None or not owns(principal, row.snapshot) or write and row.snapshot.get("actor", "local") != principal.actor:
        _fail(404, "PLAN_NOT_FOUND", "未找到评测计划")
    snapshot = row.snapshot
    if snapshot.get("visibility") == "hidden" and not principal.has("dataset:read"):
        _fail(404, "PLAN_NOT_FOUND", "未找到评测计划")
    expiry = snapshot.get("expires_at")
    if active and expiry and datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):
        _fail(409, "PLAN_EXPIRED", "评测计划已过期")
    return snapshot


@router.post("/evaluations/plan")
def plan(body: PlanRequest, response: Response, db=Depends(get_db), principal=Depends(authenticate),
         idempotency_key: str | None = Header(None)):
    require(principal, "eval:run")
    if body.baseline_evaluation_id:
        if body.profile != "regression" or body.execution_mode != "managed":
            _fail(422, "INVALID_REGRESSION_BASELINE", "基线仅用于受控回归计划")
        require(principal, "eval:read")
    config = body.agent_config.model_dump()
    _validate_config(config)
    try:
        config_id = agent_identity(config)
        payload = body.model_dump(mode="json")
        for field in ("baseline_evaluation_id", "repeat_count", "seed"):
            if payload[field] is None:
                payload.pop(field)
        fingerprint = digest(payload)
    except (ValueError, UnicodeError, RecursionError):
        _fail(422, "INVALID_AGENT_CONFIG", "配置或过滤条件无法生成稳定标识")
    plan_id = _identifier("plan", f"{principal.identity}:{idempotency_key}" if idempotency_key else None)
    previous = None if body.dry_run else db.get(EvaluationPlan, plan_id)
    if previous:
        if previous.snapshot.get("visibility") == "hidden":
            require(principal, "dataset:read")
            require(principal, "certified:run")
        if previous.request_digest != fingerprint:
            _fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定不同计划")
        response.status_code = 201
        return _plan_view(previous.snapshot)
    info, registered = dataset_record(db, body.dataset, principal)
    if info["status"] != "frozen":
        _fail(409, "DATASET_NOT_FROZEN", "新计划需要可用的冻结版本")
    hidden = info["visibility"] == "hidden"
    if hidden != (body.profile == "certified") or hidden and body.execution_mode != "managed":
        _fail(422, "INVALID_CERTIFIED_PLAN", "certified 只适用于受控执行的隐藏集")
    if hidden and (body.repeat_count is not None or body.seed is not None):
        _fail(422, "INVALID_CERTIFIED_PLAN", "certified 使用冻结配置中的重复次数和种子")
    if set(body.filters) - {"difficulty", "question_type", "domain"} or body.filters and body.profile != "capability":
        _fail(422, "INVALID_FILTER", "capability 可按难度、题型或领域过滤")
    runner_binding = None
    certification = None
    admission = None
    profile_config = registered.profile_config if registered else {"smoke_count": 5, "repeat": 1,
                                                                    "regression_tasks": []}
    profile_config_digest = registered.manifest.get("profile_config_digest") if registered else None
    if profile_config_digest and digest(profile_config) != profile_config_digest:
        _fail(409, "PROFILE_DIGEST_MISMATCH", "Profile 配置与冻结清单的摘要不符")
    if hidden:
        require(principal, "certified:run")
        try:
            _, certification = certified_binding(config, principal.tenant)
        except CliError as error:
            if not body.dry_run:
                _fail(422 if error.code == "CERTIFIED_CONFIG_NOT_APPROVED" else 503, error.code, str(error))
            admission = {"ready": False, "reason_code": error.code}
        scope = accepted_task_ids(db, body.dataset)
    else:
        if body.execution_mode in ("local", "managed"):
            runner_binding = _require_runner_config(config)
        selected = _select_tasks(public_tasks(db, body.dataset), body.profile, body.filters, profile_config)
        scope = [task["id"] for task in selected]
    if not scope:
        _fail(422, "NO_PLANNED_TASKS", "该 Profile 和过滤条件没有选中题目")
    try:
        knowledge_binding = retrieval_binding(config, info.get("knowledge_snapshot"), body.execution_mode)
    except CliError as error:
        _fail(422, error.code, str(error))
    repeats = body.repeat_count or (1 if body.profile == "smoke" else profile_config["repeat"])
    timeout = profile_config.get("trial_timeout_s", 150)
    if body.profile == "smoke":
        timeout = min(timeout, 60)
    seeds = profile_config.get("repeat_seeds", [])[:repeats]
    if body.seed is not None:
        if runner_binding is None:
            _fail(422, "RUNNER_SEED_NOT_SUPPORTED", "当前运行器不支持显式种子")
        seeds = list(range(body.seed, body.seed + repeats))
    elif body.repeat_count is not None and seeds and len(seeds) < repeats:
        _fail(422, "REPEAT_SEEDS_REQUIRED", "冻结种子数少于请求的重复次数，请显式指定 --seed")
    token_limit = profile_config.get("trial_token_limit")
    if not hidden and (seeds or token_limit) and body.execution_mode != "external" and not runner_binding:
        _fail(422, "RUNNER_BUDGET_NOT_SUPPORTED", "该运行器没有注册种子或 token 预算支持")
    expected = len(scope) * repeats
    attempt_limit = 2 if body.execution_mode == "managed" else 1
    pricing = plan_pricing(config["model"])
    estimate, estimate_reason = estimated_cost(pricing, token_limit, expected, attempt_limit)
    snapshot = {
        "dataset": body.dataset, "dataset_digest": info["dataset_digest"], "profile": body.profile,
        "profile_version": PROFILE_VERSION, "visibility": info["visibility"], "execution_mode": body.execution_mode,
        "agent_config_id": config_id, "agent_config": config, "expected_trials": expected,
        "expected_tasks": len(scope), "filters": body.filters, "repeat_count": repeats, "repeat_seeds": seeds,
        "timeout_s": timeout, "task_list_digest": digest(scope), "verifier_version": RULE_VERSION,
        "verifier_digest": RULE_DIGEST, "scoring_rules_digest": info.get("scoring_rules_digest"),
        "budget": {"concurrency": 1, "attempt_limit": attempt_limit, "timeout_s": timeout,
                   "estimated_cost": estimate, "estimate_reason": estimate_reason},
        "model_resolution": {"mode": "floating", "requested": config["model"]["snapshot"]},
        "environment_protocol": runner_binding["environment"] if runner_binding else (
            "pi-process/1" if body.execution_mode in ("local", "managed") else "external"
        ),
        "expires_at": (datetime.now(timezone.utc) + PLAN_TTL).isoformat(),
        "task_coverage": scope, "tenant": principal.tenant, "actor": principal.actor,
    }
    if pricing:
        snapshot["pricing"] = pricing
    if token_limit is not None:
        snapshot["budget"]["trial_token_limit"] = token_limit
    if runner_binding:
        snapshot["runner_binding"] = runner_binding
    if knowledge_binding:
        snapshot["retrieval_binding"] = knowledge_binding
    if body.profile == "regression":
        snapshot["regression_max_drop_bps"] = profile_config.get("regression_max_drop_bps", 0)
        if body.baseline_evaluation_id:
            snapshot["regression_baseline"] = _freeze_regression_baseline(db, principal, body.baseline_evaluation_id, snapshot)
    if hidden:
        snapshot["admission"] = admission or {"ready": True}
        snapshot["environment_protocol"] = certification and f"{certification['protocol']}:{certification['environment']}"
        if certification:
            snapshot["certified_binding"] = certification
            snapshot["model_resolution"] = {"mode": "fixed", "snapshot": certification["model_snapshot"]}
    if not hidden and body.execution_mode == "local":
        snapshot["tasks"] = selected
    elif not hidden and body.execution_mode == "external" and not body.dry_run:
        snapshot["tasks"] = [{key: value for key, value in task.items() if key in QUERY_FIELDS} for task in selected]
    if body.dry_run:
        return _plan_view(snapshot)
    _insert(db, RegisteredAgentConfig, RegisteredAgentConfig(id=config_id, content=public_config(config)))
    row = _insert(db, EvaluationPlan, EvaluationPlan(
        id=plan_id, request_digest=fingerprint, snapshot={**snapshot, "plan_id": plan_id},
    ))
    if row.request_digest != fingerprint:
        _fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定不同计划")
    response.status_code = 201
    return _plan_view(row.snapshot)


def _require_runner_config(config):
    harness, model = config["harness"], config["model"]
    if harness["adapter"] == "subprocess":
        try:
            _, binding = binding_for(config)
        except CliError as error:
            _fail(422, error.code, str(error))
        return binding
    if harness["adapter"] != "pi-local" or harness["name"].casefold() != "pi":
        _fail(422, "UNKNOWN_RUNNER", "该运行器未在当前评测服务注册")
    if set(public_config(harness)) - {"name", "adapter", "revision"} or set(public_config(model)) - {
        "name", "provider", "snapshot",
    }:
        _fail(422, "UNSUPPORTED_RUNNER_CONFIG", "本机 Pi 配置超出了已注册适配器支持范围")


@router.post("/submission-uploads", status_code=201)
def allocate(body: UploadRequest, request: Request, db=Depends(get_db), principal=Depends(authenticate),
             idempotency_key: str | None = Header(None)):
    require(principal, "submission:write")
    snapshot = _owned_plan(db, body.plan_id, principal, active=True, write=True)
    if snapshot.get("execution_mode") == "managed":
        _fail(409, "INVALID_SUBMISSION_SOURCE", "受控执行只接受 Worker 产物")
    key = f"{principal.identity}:{idempotency_key}" if idempotency_key else None
    upload_id = _identifier("upload", key)
    request_data = {**body.model_dump(), "tenant": principal.tenant, "actor": principal.actor}
    row = _insert(db, EvidenceUpload, EvidenceUpload(
        id=upload_id, capability=secrets.token_urlsafe(24),
        request_data={**request_data, "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()},
    ))
    if any(row.request_data.get(name) != value for name, value in request_data.items()):
        _fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定不同证据束")
    url = request.url_for("receive_evidence", upload_id=upload_id)
    return {"upload_id": upload_id, "upload_url": str(url), "headers": {"X-KB-Upload-Key": row.capability}}


@router.put("/submission-uploads/{upload_id}/content", status_code=204)
async def receive_evidence(upload_id: str, request: Request, x_kb_upload_key: str = Header(default=""),
                           db=Depends(get_db)):
    row = db.get(EvidenceUpload, upload_id)
    capability = x_kb_upload_key or request.query_params.get("key", "")
    if row is None or not secrets.compare_digest(capability.encode(), row.capability.encode()):
        _fail(404, "UPLOAD_NOT_FOUND", "未找到上传槽")
    expiry = row.request_data.get("expires_at")
    if expiry and datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):
        _fail(409, "UPLOAD_EXPIRED", "上传槽已过期")
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > row.request_data["size"]:
            _fail(413, "BUNDLE_TOO_LARGE", "证据束超过已声明的文件大小")
    if len(payload) != row.request_data["size"] or _digest(payload) != row.request_data["sha256"]:
        _fail(409, "UPLOAD_DIGEST_MISMATCH", "上传证据束的大小或摘要不符")
    row = db.get(EvidenceUpload, upload_id, with_for_update=True, populate_existing=True)
    if row is None or expiry and datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):
        _fail(409, "UPLOAD_EXPIRED", "上传槽已过期")
    if row.archive is None and not row.assessment:
        row.archive = bytes(payload)
        db.commit()
    return Response(status_code=204)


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
        if paths != names - {"manifest.json"} or any(
            not path.startswith("traces/") or not path.endswith((".json", ".jsonl")) for path in paths - FILE_NAMES
        ):
            _fail(422, "INVALID_BUNDLE", "额外文件必须放在 traces 下并列入 manifest")
        for item in entries:
            payload = bundle.read(item["path"])
            if len(payload) != item["size"] or _digest(payload) != item["sha256"]:
                _fail(409, "FILE_DIGEST_MISMATCH", "证据束文件与 manifest 不符")
        config = json.loads(bundle.read("config.json"))
        if config["plan_id"] != reference.plan_id or config["agent_config"] != snapshot["agent_config"]:
            _fail(409, "CONFIG_MISMATCH", "证据束的 AgentConfig 与冻结计划不符")
        trace_data = bundle.read(CLIENT_TRACE_PATH) if CLIENT_TRACE_PATH in paths else None
        return manifest, [json.loads(line) for line in bundle.read("results.jsonl").splitlines() if line.strip()], trace_data


def _load_bundle(db, reference, principal, *, lock=False):
    snapshot = _owned_plan(db, reference.plan_id, principal, write=True)
    upload = db.get(EvidenceUpload, reference.upload_id, with_for_update=lock)
    if (upload is None or (upload.archive is None and not upload.assessment) or not owns(principal, upload.request_data)
            or upload.request_data.get("actor", "local") != principal.actor):
        _fail(404, "BUNDLE_NOT_FOUND", "评测计划或上传证据束不存在")
    if (reference.plan_id != upload.request_data["plan_id"]
            or reference.manifest_digest != upload.request_data["manifest_digest"]):
        _fail(409, "BUNDLE_REFERENCE_MISMATCH", "上传槽与评测计划或摘要不匹配")
    if not upload.assessment:
        expiry = upload.request_data.get("expires_at")
        if expiry and datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):
            _fail(409, "UPLOAD_EXPIRED", "上传槽已过期")
        _owned_plan(db, reference.plan_id, principal, active=True, write=True)
    return upload, snapshot


def archive_submission(db, submission, archive, manifest):
    try:
        digest = seal_object(submission.tenant, archive)
    except EvidenceUnavailable:
        _fail(503, "ARTIFACT_STORE_UNAVAILABLE", "证据原件暂时无法封存")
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
    info, _ = dataset_record(db, snapshot["dataset"], _VerifierAccess(snapshot))
    allowed_digests = {info["dataset_digest"]}
    if snapshot["dataset"] == DEMO:
        allowed_digests.add(demo_bank()[0]["files"][0]["sha256"])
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
        manifest, rows, trace_data = _verified_files(archive, reference, snapshot, limit=limit)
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
        if trace_data is not None:
            if snapshot["visibility"] != "public" or snapshot["execution_mode"] not in {"local", "external"}:
                _fail(422, "INVALID_TRACE", "客户端 Trace 只适用于公开的本地或外部评测")
            try:
                trace_records(trace_data.splitlines(), {trace_attempt(row) for row in rows})
            except ValueError as error:
                _fail(422, "INVALID_TRACE", f"客户端 Trace 格式或 Trial 对应关系不符（{error}）")
    except (BadZipFile, CliError, KeyError, TypeError, ValueError, AttributeError, RuntimeError, RecursionError):
        _fail(422, "INVALID_BUNDLE", "证据束内容或作答格式无法读取")
    return manifest, trials


def score_trials(snapshot, bank, trials, *, managed_retrieval=False):
    outcomes = {}
    binding = snapshot.get("retrieval_binding") if managed_retrieval else None
    for key in expected_trials(snapshot):
        row = trials.get(key)
        public, golden, rules = bank[key[0]]
        retrieval_hit = observed_retrieval(binding, row, golden) if binding and row else None
        result = {"pass": False, "score": 0, "reason_code": "MISSING", "rule_version": RULE_VERSION,
                  "evidence_status": "unobserved", "citation_hit": None, "retrieval_hit": retrieval_hit}
        status = row["status"] if row else "missing"
        if status == "completed":
            try:
                result = verify(public, row["output"], golden, rules, observed_retrieval=retrieval_hit)
            except (ValueError, KeyError, TypeError):
                status = "verifier_error"
                result["reason_code"] = "VERIFIER_ERROR"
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


def store_assessments(db, submission_id, outcomes, summary, rules_digest, *, identity=None):
    set_id = _identifier("asmt", identity or submission_id)
    db.add(AssessmentSet(id=set_id, submission_id=submission_id, verifier_digest=RULE_DIGEST,
                         rules_digest=rules_digest, summary=summary))
    db.flush()
    db.add_all([Assessment(assessment_set_id=set_id, task_id=task, repeat_index=repeat, outcome=outcome)
                for (task, repeat), outcome in outcomes.items()])
    return set_id


def _project_demo(db, submission_id, snapshot, outcomes, summary):
    if (snapshot["dataset"] != DEMO or snapshot["profile"] != "full" or not summary["complete"]
            or snapshot["agent_config"]["harness"]["name"].upper() not in {"PI", "OPENCODE", "DSH"}):
        return False
    config = snapshot["agent_config"]
    now = datetime.now(timezone.utc)
    aggregate = aggregate_results(SubmissionIn(
        model=config["model"]["snapshot"], harness=config["harness"]["name"].upper(), date=now.date().isoformat(),
        config=f"{config['harness']['name']} {config['harness']['revision']}",
        note=f"服务端按冻结答案重算 {summary['passed']}/{summary['total']}。",
        results=[ResultItem(id=task_id, pass_=result["pass"], difficulty=result["difficulty"],
                            question_type=result["question_type"]) for (task_id, _), result in outcomes.items()],
    ))
    leaderboard = db.get(Content, "leaderboard_meta")
    if leaderboard:
        leaderboard.data = {**(_content(db, "leaderboard_meta") or {}), "updated_at": now.isoformat(timespec="seconds")}
    db.add(Submission(id=submission_id, **aggregate["fields"]))
    return True


@router.post("/submissions/validate")
def validate(reference: BundleReference, db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "submission:write")
    upload, snapshot = _load_bundle(db, reference, principal)
    _, trials = _bundle_rows(_uploaded_archive(db, upload), reference, snapshot)
    return {"valid": True, "total": len(trials), "expected": snapshot["expected_trials"]}


def score_submission(db, submission, *, identity=None):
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
    bank = _frozen_bank(db, snapshot)
    outcomes = score_trials(snapshot, bank, trial_rows, managed_retrieval=(
        submission.source == "managed" and bool(submission.evaluation_id) and artifact is not None
    ))
    summary = score_summary(outcomes, len(trial_rows))
    if submission.evaluation_id is None:
        summary["total_duration_ms"] = bundle_duration_ms(trial_rows.values(), summary["total"])
    if (not identity and submission.source == "managed" and submission.evaluation_id and artifact
            and snapshot.get("verifier_digest") == RULE_DIGEST and has_certified_proof(snapshot, trial_rows, summary)):
        run = db.get(Evaluation, submission.evaluation_id)
        if run.status == "completed":
            submission.trust_level = "certified"
    set_id = store_assessments(db, submission.id, outcomes, summary,
                               snapshot.get("scoring_rules_digest") or snapshot["dataset_digest"], identity=identity)
    assessment = {"submission_id": submission.id, "assessment_set_id": set_id, "plan_id": submission.plan_id,
                  "status": "scored", "review_status": submission.review_status,
                  "score_source": submission.trust_level, **summary}
    if not identity:
        if upload:
            upload.assessment = assessment
        _project_demo(db, submission.id, snapshot, outcomes, summary)
        submission.scoring_status = "scored"
    actor = Principal(submission.tenant, submission.actor, frozenset())
    audit(db, actor, submission.id, "submission.scored", assessment_set_id=set_id)
    return assessment


@router.post("/submissions", status_code=202, responses={
    **QUEUE_LIMIT_RESPONSE, 403: {"description": "Submission permission denied or token quota exhausted"},
})
def submit(reference: BundleReference, request: Request, response: Response, db=Depends(get_db),
           principal=Depends(authenticate), idempotency_key: str | None = Header(None)):
    require(principal, "submission:write")
    inline = os.environ.get("KB_EVAL_INLINE_SCORING") == "1"
    limits = None if inline else lock_admission(db, principal.tenant)
    upload, snapshot = _load_bundle(db, reference, principal, lock=True)
    submission_id = _identifier("sub", upload.id)
    request_key = None
    if idempotency_key:
        key_id = _identifier("req", f"{principal.identity}:submission:{idempotency_key}")
        request_key = EvaluationRequestKey(id=key_id, payload_digest=digest(reference.model_dump()),
                                           resource_id=submission_id)
        if _matches_existing_request(db, request_key):
            request_key = None
    response.headers["Location"] = str(request.base_url).rstrip("/") + f"/api/v2/submissions/{submission_id}"
    if upload.assessment:
        if request_key:
            _insert(db, EvaluationRequestKey, request_key)
            _matches_existing_request(db, request_key)
        return upload.assessment
    archive = _uploaded_archive(db, upload)
    manifest, _ = _bundle_rows(archive, reference, snapshot)
    require_queue_capacity(db, principal.tenant, limits)
    submission = EvaluationSubmission(id=submission_id, plan_id=reference.plan_id, upload_id=upload.id,
                                      tenant=principal.tenant, actor=principal.actor, source="artifact",
                                      trust_level="server_verified")
    db.add(submission)
    if request_key:
        db.add(request_key)
    try:
        db.flush()
        consume_submission_slot(db, principal.token_digest)
        archive_submission(db, submission, archive, manifest)
        db.flush()
        upload.archive = None
        if inline:
            assessment = score_submission(db, submission)
        else:
            enqueue(db, SCORING_JOBS[0], submission.id)
            assessment = {"submission_id": submission_id, "plan_id": reference.plan_id, "status": "pending",
                          "review_status": "pending"}
        upload.assessment = assessment
        db.commit()
    except IntegrityError:
        db.rollback()
        if request_key:
            _matches_existing_request(db, request_key)
        previous = db.get(EvidenceUpload, reference.upload_id)
        if previous and previous.assessment:
            return previous.assessment
        raise
    _invalidate()
    return assessment


def _matches_existing_request(db, proposed):
    row = db.get(EvaluationRequestKey, proposed.id)
    if row and row.payload_digest != proposed.payload_digest:
        _fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定其他提交")
    return row is not None
