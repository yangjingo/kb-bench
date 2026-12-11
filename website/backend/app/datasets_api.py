"""Version registry, trusted task storage, and authorized public downloads."""

from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from unicodedata import normalize

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import undefer
from sqlalchemy.orm.exc import StaleDataError

from src.kb_core.bundle import QUERY_FIELDS, manifest_digest
from src.kb_core.errors import BenchmarkError
from src.kb_core.identity import canonical_json, digest
from src.kb_core.verifier import RULE_NAMES, verify

from .db import get_db
from .evaluation_auth import ANONYMOUS, authenticate, fail, operation_id, require
from .evaluation_knowledge import SHA256_PATTERN, load_corpus
from .models import DatasetTask, DatasetVersion, EvaluationAuditEvent


router = APIRouter(prefix="/api/v2", generate_unique_id_function=operation_id)
DEMO = "demo950@demo950"
BANK = Path(__file__).resolve().parents[1] / "seed_data/evalset_demo950.jsonl"
DEMO_SOURCE_SHA = "7c8ec35bffb3b36b8d6912a2bb0d1a1a1c7f3cfd16835112f801738b667933c4"
COMPONENT = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}$"
TASK_ID = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
FILE = "evalset.jsonl"


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DatasetDraft(StrictBody):
    track: str = Field(pattern=COMPONENT)
    version: str = Field(pattern=COMPONENT)
    source_revision: str = Field(min_length=1, max_length=128)
    visibility: Literal["public", "hidden"] = "public"
    smoke_count: int = Field(default=5, ge=1, le=100)
    regression_tasks: list[Annotated[str, Field(pattern=TASK_ID)]] = Field(default_factory=list, max_length=1000)
    regression_max_drop_bps: int = Field(default=0, ge=0, le=10000, strict=True)
    repeat: int = Field(default=1, ge=1, le=5)
    repeat_seeds: list[Annotated[int, Field(ge=0, le=4294967295)]] = Field(default_factory=list, max_length=5)
    trial_timeout_s: int = Field(default=150, ge=1, le=300)
    trial_token_limit: int | None = Field(default=None, ge=1, le=1000000)
    knowledge_snapshot: str | None = Field(default=None, pattern=SHA256_PATTERN)


class TaskInput(StrictBody):
    id: str = Field(pattern=TASK_ID)
    status: Literal["ACCEPTED", "DRAFT", "REJECTED"] = "ACCEPTED"
    question: str = Field(min_length=1, max_length=32000)
    difficulty: Literal["L1", "L2", "L3", "L4", "L5"]
    question_type: str = Field(min_length=1, max_length=80)
    domain: str = Field(default="", max_length=120)
    tags: list[str] = Field(default_factory=list, max_length=100)
    format: Literal["single", "multi", "boolean", "short_answer", "numeric", "structured", "set"] = "short_answer"
    options: dict[str, str] = Field(default_factory=dict, max_length=26)
    output_schema: dict | None = None
    evidence_policy: Literal["none", "cite_source"] = "none"
    golden: dict
    rules: dict


class BulkInput(StrictBody):
    tasks: list[TaskInput] = Field(min_length=1, max_length=2000)


def bytes_digest(payload):
    return hashlib.sha256(payload).hexdigest()


def _manifest(track, version, source_revision, visibility, tasks, raw, *, rules_digest=None, knowledge_snapshot=None,
              profile_config_digest=None):
    manifest = {
        "schema_version": "dataset_manifest/v2", "track": track, "version": version,
        "source_revision": source_revision, "visibility": visibility, "task_count": tasks,
        "files": [{"path": FILE, "size": len(raw), "sha256": bytes_digest(raw)}],
    }
    if rules_digest:
        manifest["scoring_rules_digest"] = rules_digest
    if knowledge_snapshot:
        manifest["knowledge_snapshot"] = knowledge_snapshot
    if profile_config_digest:
        manifest["profile_config_digest"] = profile_config_digest
    return {**manifest, "manifest_digest": manifest_digest(manifest)}


@lru_cache(maxsize=1)
def demo_bank():
    raw = BANK.read_bytes()
    if bytes_digest(raw) != DEMO_SOURCE_SHA:
        fail(503, "DATASET_ARTIFACT_MISMATCH", "Demo950 原始文件与冻结摘要不符")
    tasks = {task["id"]: task for line in raw.splitlines() if line.strip()
             for task in [json.loads(line)] if task.get("status") == "ACCEPTED"}
    return _manifest("demo950", "demo950", DEMO_SOURCE_SHA, "public", len(tasks), raw), raw, tasks


def _dataset_profiles(status, visibility, task_count, *, has_regression=False):
    if status != "frozen" or not task_count:
        return []
    if visibility == "hidden":
        return [{"profile": "certified", "modes": ["managed"]}]
    profiles = ["smoke", "capability", "full"]
    if has_regression:
        profiles.append("regression")
    return [{"profile": profile, "modes": ["local", "managed"]} for profile in profiles]


def _metadata(row):
    public = {"dataset_id": row.id, "track": row.track, "version": row.version,
              "visibility": row.visibility, "status": row.status}
    if row.manifest:
        public.update(task_count=row.manifest["task_count"], dataset_digest=row.manifest["manifest_digest"])
        if row.manifest.get("scoring_rules_digest"):
            public["scoring_rules_digest"] = row.manifest["scoring_rules_digest"]
        if row.manifest.get("knowledge_snapshot"):
            public["knowledge_snapshot"] = row.manifest["knowledge_snapshot"]
    public["profiles"] = _dataset_profiles(row.status, row.visibility, public.get("task_count"),
                                          has_regression=bool(row.profile_config.get("regression_tasks")))
    return public


def _demo_metadata():
    manifest, _, _ = demo_bank()
    return {
        "dataset_id": DEMO, "track": "demo950", "version": "demo950", "status": "frozen",
        "visibility": "public", "task_count": manifest["task_count"], "dataset_digest": manifest["manifest_digest"],
        "profiles": _dataset_profiles("frozen", "public", manifest["task_count"]),
        "file_sha256": bytes_digest(_demo_query_file()), "scoring_rules_digest": scoring_rules_digest(trusted_bank(None, DEMO)),
    }


def _readable(row, principal):
    if row.status == "draft":
        return principal.tenant == row.tenant and principal.has("dataset:publish")
    return row.visibility == "public" or principal.tenant == row.tenant and principal.has("dataset:read")


def dataset_record(db, dataset_id, principal=ANONYMOUS):
    if dataset_id == DEMO:
        return _demo_metadata(), None
    row = db.get(DatasetVersion, dataset_id)
    if not row or not _readable(row, principal):
        fail(404, "DATASET_NOT_FOUND", "未找到该评测集")
    return _metadata(row), row


def public_demo_task(task):
    return {key: task[key] for key in ("id", "format", "options", "question", "difficulty", "question_type")}


def trusted_bank(db, dataset_id):
    if dataset_id == DEMO:
        return {
            task_id: (
                public_demo_task(task), {"answer": task["answer_labels"]},
                {"kind": "set_match" if task["format"] == "multi" else "exact_match"},
            )
            for task_id, task in demo_bank()[2].items()
        }
    rows = db.scalars(select(DatasetTask).options(undefer(DatasetTask.golden), undefer(DatasetTask.rules))
                      .where(DatasetTask.dataset_id == dataset_id).order_by(DatasetTask.position, DatasetTask.task_id))
    return {row.task_id: (row.public, row.golden, row.rules) for row in rows if row.public["status"] == "ACCEPTED"}


def scoring_rules_digest(bank):
    return digest([[task_id, row[2]] for task_id, row in bank.items()])


def public_tasks(db, dataset_id):
    if dataset_id == DEMO:
        return [public_demo_task(task) for task in demo_bank()[2].values()]
    public = db.scalars(select(DatasetTask.public).where(DatasetTask.dataset_id == dataset_id)
                        .order_by(DatasetTask.position, DatasetTask.task_id))
    return [task for task in public if task["status"] == "ACCEPTED"]


def _accepted_tasks(dataset_id):
    return (DatasetTask.dataset_id == dataset_id, DatasetTask.public["status"].as_string() == "ACCEPTED")


def accepted_task_ids(db, dataset_id):
    return list(db.scalars(select(DatasetTask.task_id).where(*_accepted_tasks(dataset_id))
                           .order_by(DatasetTask.position, DatasetTask.task_id)))


def accepted_task(db, dataset_id, task_id):
    return db.scalar(select(DatasetTask.public).where(*_accepted_tasks(dataset_id), DatasetTask.task_id == task_id))


def page(items, cursor, limit, identifier):
    items = [item for item in items if not cursor or identifier(item) > cursor]
    entries = items[:limit]
    return {"items": entries, "next_cursor": identifier(entries[-1]) if len(items) > limit else None}


@router.get("/datasets")
def list_datasets(response: Response, track: str = "", status: str = "", cursor: str = "",
                  limit: int = Query(50, ge=1, le=200), owned: bool = False,
                  db=Depends(get_db), principal=Depends(authenticate)):
    statement = select(DatasetVersion)
    if owned:
        response.headers["Cache-Control"] = "private, no-store"
        require(principal, "dataset:publish")
        statement = statement.where(DatasetVersion.tenant == principal.tenant)
    if track:
        statement = statement.where(DatasetVersion.track == track)
    if status:
        statement = statement.where(DatasetVersion.status == status)
    items = [_metadata(row) for row in db.scalars(statement) if _readable(row, principal)]
    if not owned and track in ("", "demo950") and status in ("", "frozen"):
        items.append(_demo_metadata())
    result = page(sorted(items, key=lambda item: item["dataset_id"]), cursor, limit, lambda item: item["dataset_id"])
    if owned:
        drafts = {item["dataset_id"]: item for item in result["items"] if item["status"] == "draft"}
        if drafts:
            counts = dict(db.execute(
                select(DatasetTask.dataset_id, func.count()).where(DatasetTask.dataset_id.in_(list(drafts)))
                .group_by(DatasetTask.dataset_id)
            ).all())
            for dataset_id, item in drafts.items():
                item["task_count"] = counts.get(dataset_id, 0)
    return result


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    return dataset_record(db, dataset_id, principal)[0]


def _query_file(tasks):
    return b"".join(canonical_json({key: task[key] for key in QUERY_FIELDS if key in task}) + b"\n" for task in tasks)


@lru_cache(maxsize=1)
def _demo_query_file():
    return _query_file(demo_bank()[2].values())


def _query_download(db, principal, dataset_id):
    info, row = dataset_record(db, dataset_id, principal)
    if info["visibility"] != "public" or info["status"] == "draft":
        fail(404, "DOWNLOAD_NOT_FOUND", "此评测集没有可下载文件")
    frozen_manifest = row.manifest if row else demo_bank()[0]
    raw = _query_file(public_tasks(db, dataset_id)) if row else _demo_query_file()
    manifest = {
        **frozen_manifest,
        "dataset_digest": info["dataset_digest"],
        "projection": "query_only",
        "files": [{"path": FILE, "size": len(raw), "sha256": bytes_digest(raw)}],
    }
    manifest.pop("manifest_digest")
    manifest["manifest_digest"] = manifest_digest(manifest)
    return manifest, raw


@router.get("/datasets/{dataset_id}/manifest")
def dataset_manifest(dataset_id: str, request: Request, response: Response,
                     db=Depends(get_db), principal=Depends(authenticate)):
    manifest, _ = _query_download(db, principal, dataset_id)
    response.headers["Cache-Control"] = "no-store"
    url = str(request.url_for("download_evalset", dataset_id=dataset_id))
    return {"manifest": manifest, "manifest_digest": manifest["manifest_digest"], "download_urls": {FILE: url}}


@router.get("/datasets/{dataset_id}/files/evalset.jsonl", name="download_evalset")
def download_evalset(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    manifest, raw = _query_download(db, principal, dataset_id)
    file_digest = manifest["files"][0]["sha256"]
    return Response(raw, media_type="application/x-ndjson", headers={"ETag": f'"{file_digest}"', "Cache-Control": "no-store"})


@router.get("/datasets/{dataset_id}/tasks")
def dataset_tasks(dataset_id: str, cursor: str = "", limit: int = Query(50, ge=1, le=200),
                  db=Depends(get_db), principal=Depends(authenticate)):
    info, _ = dataset_record(db, dataset_id, principal)
    if info["visibility"] != "public":
        fail(404, "TASKS_NOT_FOUND", "此评测集的题目由受控执行按需读取")
    tasks = sorted(public_tasks(db, dataset_id), key=lambda task: task["id"])
    return page(tasks, cursor, limit, lambda task: task["id"])


def audit(db, principal, resource_id, action, **data):
    db.add(EvaluationAuditEvent(resource_id=resource_id, tenant=principal.tenant, actor=principal.actor,
                                action=action, event_data=data))


def _commit(db):
    try:
        db.commit()
    except (StaleDataError, IntegrityError):
        db.rollback()
        fail(409, "DATASET_EDIT_CONFLICT", "该数据版本已被其他请求修改")


@router.post("/datasets", status_code=201)
def create_dataset(body: DatasetDraft, db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "dataset:publish")
    if body.repeat_seeds and len(body.repeat_seeds) != body.repeat:
        fail(422, "INVALID_REPEAT_SEEDS", "种子数必须与冻结重复轮数一致")
    dataset_id = f"{body.track}@{body.version}"
    if dataset_id == DEMO or db.get(DatasetVersion, dataset_id):
        fail(409, "DATASET_EXISTS", "该 track@version 已存在")
    row = DatasetVersion(id=dataset_id, track=body.track, version=body.version, tenant=principal.tenant,
                         visibility=body.visibility, source_revision=body.source_revision,
                         profile_config=body.model_dump(include={
                             "smoke_count", "regression_tasks", "regression_max_drop_bps", "repeat", "repeat_seeds", "trial_timeout_s",
                             "trial_token_limit", "knowledge_snapshot",
                         }))
    db.add(row)
    audit(db, principal, dataset_id, "dataset.created")
    _commit(db)
    return _metadata(row)


def _editable(db, dataset_id, principal):
    require(principal, "dataset:publish")
    if dataset_id == DEMO:
        fail(409, "DATASET_FROZEN", "数据集已经冻结")
    row = db.get(DatasetVersion, dataset_id)
    if row is None or row.tenant != principal.tenant:
        fail(404, "DATASET_NOT_FOUND", "未找到该评测集")
    return row


def _validate_task(task):
    kind = task.rules.get("kind")
    format_rules = {
        "single": {"exact_match"}, "multi": {"set_match"}, "boolean": {"exact_match"},
        "short_answer": {"exact_match", "alias_match"}, "numeric": {"numeric_match"},
        "set": {"set_match"}, "structured": {"schema_match"},
    }
    if not isinstance(kind, str) or kind not in RULE_NAMES or kind not in format_rules[task.format]:
        fail(422, "INVALID_TASK_RULE", "题目格式与评分规则不匹配")
    if task.format in ("single", "multi"):
        if len(task.options) < 2 or any(not re.fullmatch(r"[A-Z]", key) for key in task.options):
            fail(422, "INVALID_TASK_OPTIONS", "选择题需要有效的选项标记")
    golden = task.golden
    try:
        expected = golden["answer"]
        if task.format == "boolean" and type(expected) is not bool:
            raise ValueError("invalid boolean")
        if task.format in ("single", "multi") and (
            not isinstance(expected, list) or not expected or len(set(expected)) != len(expected)
            or not set(expected) <= task.options.keys() or task.format == "single" and len(expected) != 1
        ):
            raise ValueError("invalid choices")
        for key in ("source_citations", "citations"):
            if not isinstance(golden.get(key, []), list) or any(not isinstance(v, str) or not v.strip()
                                                                for v in golden.get(key, [])):
                raise ValueError("invalid citations")
        if not set(golden.get("citations", [])) <= set(golden.get("source_citations", golden.get("citations", []))):
            raise ValueError("unresolvable citations")
        if task.format == "structured":
            from jsonschema import Draft202012Validator
            from jsonschema.exceptions import SchemaError

            try:
                Draft202012Validator.check_schema(task.rules.get("schema"))
                if task.output_schema:
                    Draft202012Validator.check_schema(task.output_schema)
            except SchemaError as exc:
                raise ValueError("invalid schema") from exc
        output = ", ".join(expected) if task.format in ("single", "multi") else expected
        if not verify(task.model_dump(), {"answer": output}, golden, task.rules)["pass"]:
            raise ValueError("unscorable reference")
        canonical_json(task.model_dump())
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, UnicodeError):
        fail(422, "INVALID_TASK_GOLDEN", "题目参考值、证据或 Schema 无法按规则校验")


@router.post("/datasets/{dataset_id}/tasks/bulk")
def import_tasks(dataset_id: str, body: BulkInput, db=Depends(get_db), principal=Depends(authenticate)):
    dataset = _editable(db, dataset_id, principal)
    if dataset.status != "draft":
        fail(409, "DATASET_FROZEN", "冻结或退役评测集不可改写")
    if len({task.id for task in body.tasks}) != len(body.tasks):
        fail(422, "DUPLICATE_TASK", "批次中存在重复题目")
    for task in body.tasks:
        _validate_task(task)
    rows = db.scalars(select(DatasetTask).where(DatasetTask.dataset_id == dataset_id))
    existing = {row.task_id: row for row in rows}
    next_position = max((row.position for row in existing.values()), default=0)
    for task in body.tasks:
        row = existing.get(task.id)
        if not row:
            next_position += 1
            row = DatasetTask(dataset_id=dataset_id, task_id=task.id, position=next_position)
            db.add(row)
        row.public = task.model_dump(exclude={"golden", "rules"})
        row.golden, row.rules = task.golden, task.rules
    dataset.revision += 1
    audit(db, principal, dataset_id, "dataset.tasks_imported", count=len(body.tasks))
    _commit(db)
    return {"dataset_id": dataset_id, "imported": len(body.tasks),
            "task_count": len(existing.keys() | {task.id for task in body.tasks})}


def _question_key(question):
    return "".join(char for char in normalize("NFKC", question).casefold() if char.isalnum())


def _overlap(tasks, public):
    existing = [_question_key(question) for question in public]
    for task in tasks:
        question = _question_key(task["question"])
        for known in existing:
            if question == known or (
                min(len(question), len(known)) >= 12
                and SequenceMatcher(None, question, known).ratio() >= 0.9
            ):
                return True
    return False


@router.post("/datasets/{dataset_id}/publish")
def publish_dataset(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    dataset = _editable(db, dataset_id, principal)
    if dataset.status == "frozen":
        return _metadata(dataset)
    if dataset.status != "draft":
        fail(409, "DATASET_FROZEN", "退役版本不能再次发布")
    bank = trusted_bank(db, dataset_id)
    if not bank:
        fail(422, "NO_ACCEPTED_TASKS", "冻结前至少需要一道 ACCEPTED 题")
    regression = dataset.profile_config["regression_tasks"]
    if len(set(regression)) != len(regression) or not set(regression) <= bank.keys():
        fail(422, "INVALID_REGRESSION_TASKS", "回归清单必须引用不同的 ACCEPTED 题")
    knowledge_snapshot = dataset.profile_config.get("knowledge_snapshot")
    if knowledge_snapshot:
        try:
            chunks = load_corpus(dataset.tenant, knowledge_snapshot)
        except BenchmarkError as error:
            fail(503, error.code, str(error))
        for task, golden, _ in bank.values():
            citations = golden.get("citations", [])
            if (not chunks.keys() >= set(golden.get("source_citations", citations))
                    or task.get("evidence_policy") == "cite_source" and not citations):
                fail(422, "EVIDENCE_NOT_IN_SNAPSHOT", "参考证据必须指向冻结知识库中的有效片段")
    elif any(task.get("evidence_policy") == "cite_source" for task, _, _ in bank.values()):
        fail(422, "KNOWLEDGE_SNAPSHOT_REQUIRED", "带证据题需要绑定冻结知识库快照")
    if dataset.visibility == "hidden":
        published = db.scalars(select(DatasetVersion.id).where(
            DatasetVersion.visibility == "public", DatasetVersion.status.in_(["frozen", "retired"]),
        ))
        known = (task["question"] for ref in [DEMO, *published] for task in public_tasks(db, ref))
        if _overlap([record[0] for record in bank.values()], known):
            audit(db, principal, dataset_id, "dataset.overlap_detected")
            _commit(db)
            fail(409, "DATASET_OVERLAP", "隐藏题与已公开题目存在重叠")
    raw = b"".join(canonical_json({**task, "golden": golden, "rules": rules}) + b"\n"
                   for task, golden, rules in bank.values())
    manifest = _manifest(dataset.track, dataset.version, dataset.source_revision, dataset.visibility, len(bank), raw,
                         rules_digest=scoring_rules_digest(bank), knowledge_snapshot=knowledge_snapshot,
                         profile_config_digest=digest(dataset.profile_config))
    dataset.status, dataset.manifest, dataset.payload = "frozen", manifest, raw
    audit(db, principal, dataset_id, "dataset.published", manifest_digest=manifest["manifest_digest"])
    _commit(db)
    return _metadata(dataset)


@router.post("/datasets/{dataset_id}/retire")
def retire_dataset(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    dataset = _editable(db, dataset_id, principal)
    if dataset.status == "draft":
        fail(409, "DATASET_NOT_FROZEN", "只有冻结版本可以退役")
    if dataset.status == "frozen":
        dataset.status = "retired"
        audit(db, principal, dataset_id, "dataset.retired")
        _commit(db)
    return _metadata(dataset)
