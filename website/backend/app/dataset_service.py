"""Dataset registry, frozen task projections, and publication rules."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from unicodedata import normalize

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import undefer
from sqlalchemy.orm.exc import StaleDataError

from src.kb_core.bundle import ARTIFACT_PACKAGE, QUERY_FIELDS, manifest_digest
from src.kb_core.identity import canonical_json, digest
from src.kb_core.verifier import RULE_NAMES, validate_reference

from .evaluation_auth import ANONYMOUS, fail, require
from .models import DatasetTask, DatasetVersion, EvaluationAuditEvent


DEMO = "demo950@demo950"
BANK = Path(__file__).resolve().parents[1] / "seed_data/evalset_demo950.jsonl"
DEMO_SOURCE_SHA = "7c8ec35bffb3b36b8d6912a2bb0d1a1a1c7f3cfd16835112f801738b667933c4"
COMPONENT = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}$"
TASK_ID = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"
FILE = "evalset.jsonl"


def bytes_digest(payload):
    return hashlib.sha256(payload).hexdigest()


def _manifest(track, version, source_revision, visibility, tasks, raw, *, rules_digest=None,
              profile_config_digest=None, attribution=None, artifact=False):
    manifest = {
        "schema_version": "dataset_manifest/v2", "track": track, "version": version,
        "source_revision": source_revision, "visibility": visibility, "task_count": tasks,
        "files": [{"path": ARTIFACT_PACKAGE if artifact else FILE, "size": len(raw), "sha256": bytes_digest(raw)}],
    }
    if artifact:
        manifest["submission_kind"] = "artifact"
    if rules_digest:
        manifest["scoring_rules_digest"] = rules_digest
    if profile_config_digest:
        manifest["profile_config_digest"] = profile_config_digest
    if attribution:
        manifest["attribution"] = attribution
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
    if status != "frozen" or not task_count or visibility != "public":
        return []
    profiles = ["smoke", "capability", "full"]
    if has_regression:
        profiles.append("regression")
    return [{"profile": profile, "modes": ["local", "managed", "external"]} for profile in profiles]


def _metadata(row):
    public = {"dataset_id": row.id, "track": row.track, "version": row.version,
              "visibility": row.visibility, "status": row.status}
    if row.manifest:
        public.update(task_count=row.manifest["task_count"], dataset_digest=row.manifest["manifest_digest"])
        if row.manifest.get("attribution"):
            public["attribution"] = row.manifest["attribution"]
        if row.manifest.get("scoring_rules_digest"):
            public["scoring_rules_digest"] = row.manifest["scoring_rules_digest"]
        if row.manifest.get("knowledge_snapshot"):
            public["knowledge_snapshot"] = row.manifest["knowledge_snapshot"]
    if row.id == DEMO:
        public.update(builtin=True, file_sha256=row.profile_config["file_sha256"],
                      scoring_rules_digest=row.profile_config["scoring_rules_digest"])
    public["profiles"] = _dataset_profiles(row.status, row.visibility, public.get("task_count"),
                                          has_regression=bool(row.profile_config.get("regression_tasks")))
    if row.manifest and row.manifest.get("submission_kind") == "artifact":
        public["submission_kind"] = "artifact"
        public["profiles"] = [{"profile": "full", "modes": ["external"]}] if row.status == "frozen" else []
    if public.get("knowledge_snapshot"):
        public["profiles"] = []
    return public


@lru_cache(maxsize=1)
def _demo_metadata():
    manifest, _, _ = demo_bank()
    return {
        "dataset_id": DEMO, "track": "demo950", "version": "demo950", "status": "frozen", "builtin": True,
        "visibility": "public", "task_count": manifest["task_count"], "dataset_digest": manifest["manifest_digest"],
        "profiles": _dataset_profiles("frozen", "public", manifest["task_count"]),
        "file_sha256": bytes_digest(_demo_query_file()), "scoring_rules_digest": scoring_rules_digest(_demo_trusted_bank()),
    }


def _readable(row, principal):
    if row.status == "draft":
        return principal.tenant == row.tenant and principal.has("dataset:publish")
    return row.visibility == "public" or principal.tenant == row.tenant and principal.has("dataset:read")


def dataset_record(db, dataset_id, principal=ANONYMOUS):
    row = db.get(DatasetVersion, dataset_id)
    if dataset_id == DEMO and row is None:
        return _demo_metadata(), None
    if not row or not _readable(row, principal):
        fail(404, "DATASET_NOT_FOUND", "未找到该评测集")
    return _metadata(row), row


def public_demo_task(task):
    return {key: task[key] for key in ("id", "format", "options", "question", "difficulty", "question_type")}


def _demo_trusted_bank():
    return {
        task_id: (
            public_demo_task(task), {"answer": task["answer_labels"]},
            {"kind": "set_match" if task["format"] == "multi" else "exact_match"},
        )
        for task_id, task in demo_bank()[2].items()
    }


def register_demo_dataset(db):
    if db.get(DatasetVersion, DEMO) is not None:
        return
    manifest, raw, _ = demo_bank()
    info = _demo_metadata()
    statement = insert(DatasetVersion).values(
        id=DEMO, track="demo950", version="demo950", tenant="local", visibility="public", status="frozen",
        source_revision=manifest["source_revision"], manifest=manifest, payload=raw,
        profile_config={"smoke_count": 5, "repeat": 1, "regression_tasks": [],
                        "file_sha256": info["file_sha256"], "scoring_rules_digest": info["scoring_rules_digest"]},
    ).on_conflict_do_nothing(index_elements=["id"])
    if db.execute(statement).rowcount == 1:
        db.add_all(DatasetTask(dataset_id=DEMO, task_id=task_id, position=position,
                               public={**task, "status": "ACCEPTED"}, golden=golden, rules=rules)
                   for position, (task_id, (task, golden, rules)) in enumerate(_demo_trusted_bank().items(), start=1))
    db.commit()


def trusted_bank(db, dataset_id):
    if dataset_id == DEMO and db.get(DatasetVersion, DEMO) is None:
        return _demo_trusted_bank()
    rows = db.scalars(select(DatasetTask).options(undefer(DatasetTask.golden), undefer(DatasetTask.rules))
                      .where(DatasetTask.dataset_id == dataset_id).order_by(DatasetTask.position, DatasetTask.task_id))
    return {row.task_id: (public_demo_task(row.public) if dataset_id == DEMO else row.public, row.golden, row.rules)
            for row in rows if row.public["status"] == "ACCEPTED"}


def scoring_rules_digest(bank):
    return digest([[task_id, row[2]] for task_id, row in bank.items()])


def public_tasks(db, dataset_id):
    if dataset_id == DEMO and db.get(DatasetVersion, DEMO) is None:
        return [public_demo_task(task) for task in demo_bank()[2].values()]
    public = db.scalars(select(DatasetTask.public).where(DatasetTask.dataset_id == dataset_id)
                        .order_by(DatasetTask.position, DatasetTask.task_id))
    return [public_demo_task(task) if dataset_id == DEMO else task for task in public if task["status"] == "ACCEPTED"]


def _accepted_tasks(dataset_id):
    return (DatasetTask.dataset_id == dataset_id, DatasetTask.public["status"].as_string() == "ACCEPTED")


def accepted_task(db, dataset_id, task_id):
    task = db.scalar(select(DatasetTask.public).where(*_accepted_tasks(dataset_id), DatasetTask.task_id == task_id))
    if dataset_id != DEMO:
        return task
    if task is None and db.get(DatasetVersion, DEMO) is None:
        task = demo_bank()[2].get(task_id)
    return public_demo_task(task) if task else None


def page(items, cursor, limit, identifier):
    items = [item for item in items if not cursor or identifier(item) > cursor]
    entries = items[:limit]
    return {"items": entries, "next_cursor": identifier(entries[-1]) if len(items) > limit else None}


def list_datasets(db, principal, *, track, status, cursor, limit, owned):
    statement = select(DatasetVersion)
    if owned:
        require(principal, "dataset:publish")
        statement = statement.where(DatasetVersion.tenant == principal.tenant)
    if track:
        statement = statement.where(DatasetVersion.track == track)
    if status:
        statement = statement.where(DatasetVersion.status == status)
    items = [_metadata(row) for row in db.scalars(statement) if _readable(row, principal)]
    if not owned and track in ("", "demo950") and status in ("", "frozen") and db.get(DatasetVersion, DEMO) is None:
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


def _query_file(tasks):
    return b"".join(canonical_json({key: task[key] for key in QUERY_FIELDS if key in task}) + b"\n" for task in tasks)


@lru_cache(maxsize=1)
def _demo_query_file():
    return _query_file(demo_bank()[2].values())


def query_download(db, principal, dataset_id, *, package=False):
    info, row = dataset_record(db, dataset_id, principal)
    if info["visibility"] != "public" or info["status"] == "draft":
        fail(404, "DOWNLOAD_NOT_FOUND", "此评测集没有可下载文件")
    frozen_manifest = row.manifest if row else demo_bank()[0]
    if package:
        if info.get("submission_kind") != "artifact":
            fail(404, "DOWNLOAD_NOT_FOUND", "此评测集没有产物题包")
        raw = row.payload
        if not raw or bytes_digest(raw) != frozen_manifest["files"][0]["sha256"]:
            fail(503, "DATASET_ARTIFACT_MISMATCH", "产物题包与冻结摘要不符")
        path = ARTIFACT_PACKAGE
    else:
        raw = _query_file(public_tasks(db, dataset_id)) if row else _demo_query_file()
        path = FILE
    manifest = {
        **frozen_manifest,
        "dataset_digest": info["dataset_digest"],
        "projection": "public_package" if package else "query_only",
        "files": [{"path": path, "size": len(raw), "sha256": bytes_digest(raw)}],
    }
    manifest.pop("manifest_digest")
    manifest["manifest_digest"] = manifest_digest(manifest)
    return manifest, raw


# A small bank fits in a single read. Avoid a second round trip for ids or example bodies.
SMALL_BANK = 256


def dataset_tasks(db, principal, dataset_id, *, cursor, limit):
    info, row = dataset_record(db, dataset_id, principal)
    if info["visibility"] != "public":
        fail(404, "TASKS_NOT_FOUND", "此评测集的题目由受控执行按需读取")
    if row is None or info.get("task_count", 0) <= SMALL_BANK:
        tasks = sorted(public_tasks(db, dataset_id), key=lambda task: task["id"])
    else:
        # Use the composite key unless a legacy import has different public ids.
        key, public_id = DatasetTask.task_id, DatasetTask.public["id"].as_string()
        mismatch = select(key).where(DatasetTask.dataset_id == dataset_id, key != public_id).limit(1)
        if db.scalar(mismatch) is not None:
            key = public_id
        query = select(DatasetTask.public).where(*_accepted_tasks(dataset_id), key > cursor).order_by(key)
        tasks = [public_demo_task(t) if dataset_id == DEMO else t for t in db.scalars(query.limit(limit + 1))]
    return page(tasks, cursor, limit, lambda task: task["id"])


def dataset_overview(db, principal, dataset_id):
    info, row = dataset_record(db, dataset_id, principal)
    if info["visibility"] != "public" or info["status"] == "draft":
        fail(404, "DATASET_OVERVIEW_NOT_FOUND", "此评测集没有公开详情")
    counts, samples = Counter(), defaultdict(list)
    tasks = None
    if row is None or info.get("task_count", 0) <= SMALL_BANK:
        tasks = public_tasks(db, dataset_id)
        labels = ((key, t["difficulty"], t["question_type"]) for key, t in enumerate(tasks))
    else:
        task = DatasetTask
        ordered = (select(task.task_id, task.public["difficulty"].as_string(), task.public["question_type"].as_string())
                   .where(*_accepted_tasks(dataset_id)).order_by(task.position, task.task_id).subquery())
        # Fetch only the three ordered labels in one SQLite result, avoiding one cursor step per question.
        labels = json.loads(db.scalar(select(func.json_group_array(func.json_array(*ordered.c)))))
    for key, level, kind in labels:
        counts[level, kind] += 1
        if len(samples[level]) < 2:
            samples[level].append(key)
    keys = [key for level in sorted(samples) for key in samples[level]]
    if tasks is None:
        tasks = dict(db.execute(select(task.task_id, task.public)
                                .where(task.dataset_id == dataset_id, task.task_id.in_(keys))).all())
        if dataset_id == DEMO:
            tasks = {key: public_demo_task(tasks[key]) for key in keys}
    return {"dataset": info,
            "distribution": [{"difficulty": level, "question_type": kind, "count": count}
                             for (level, kind), count in sorted(counts.items())],
            "examples": [{k: tasks[key][k] for k in QUERY_FIELDS if k in tasks[key]} for key in keys]}


def audit(db, principal, resource_id, action, **data):
    db.add(EvaluationAuditEvent(resource_id=resource_id, tenant=principal.tenant, actor=principal.actor,
                                action=action, event_data=data))


def _commit(db, *, commit=True):
    try:
        if commit:
            db.commit()
        else:
            db.flush()
    except (StaleDataError, IntegrityError):
        db.rollback()
        fail(409, "DATASET_EDIT_CONFLICT", "该数据版本已被其他请求修改")


def create_dataset(db, principal, body, *, commit=True):
    require(principal, "dataset:publish")
    if body.knowledge_snapshot is not None:
        fail(422, "RETRIEVAL_REMOVED", "请移除 knowledge_snapshot，并将必要材料放在题目或公开题包中")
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
    _commit(db, commit=commit)
    return _metadata(row)


def _editable(db, dataset_id, principal, *, allow_builtin=False):
    require(principal, "dataset:publish")
    if dataset_id == DEMO and not allow_builtin:
        fail(409, "DATASET_FROZEN", "数据集已经冻结")
    row = db.get(DatasetVersion, dataset_id)
    if row is None or row.tenant != principal.tenant:
        fail(404, "DATASET_NOT_FOUND", "未找到该评测集")
    return row


def _validate_task(task):
    if task.evidence_policy == "cite_source":
        fail(422, "RETRIEVAL_REMOVED", "不再支持依赖知识库快照的题目")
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
        if task.format not in ("single", "multi"):
            validate_reference(expected, task.rules)
        canonical_json(task.model_dump())
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, UnicodeError):
        fail(422, "INVALID_TASK_GOLDEN", "题目参考值、证据或 Schema 无法按规则校验")


def import_tasks(db, principal, dataset_id, body, *, commit=True):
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
    _commit(db, commit=commit)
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


def publish_dataset(db, principal, dataset_id, *, commit=True, public_package=None):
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
    if dataset.profile_config.get("knowledge_snapshot") or any(
        task.get("evidence_policy") == "cite_source" for task, _, _ in bank.values()
    ):
        fail(409, "RETRIEVAL_REMOVED", "旧知识库草稿无法发布，请创建独立的评测集版本")
    if dataset.visibility == "hidden":
        published = db.scalars(select(DatasetVersion.id).where(
            DatasetVersion.visibility == "public", DatasetVersion.status.in_(["frozen", "retired"]),
        ))
        known = (task["question"] for ref in dict.fromkeys([DEMO, *published]) for task in public_tasks(db, ref))
        if _overlap([record[0] for record in bank.values()], known):
            audit(db, principal, dataset_id, "dataset.overlap_detected")
            _commit(db, commit=commit)
            fail(409, "DATASET_OVERLAP", "隐藏题与已公开题目存在重叠")
    raw = public_package if public_package is not None else b"".join(
        canonical_json({**task, "golden": golden, "rules": rules}) + b"\n" for task, golden, rules in bank.values()
    )
    manifest = _manifest(dataset.track, dataset.version, dataset.source_revision, dataset.visibility, len(bank), raw,
                         rules_digest=scoring_rules_digest(bank),
                         profile_config_digest=digest(dataset.profile_config),
                         attribution=dataset.profile_config.get("attribution"), artifact=public_package is not None)
    dataset.status, dataset.manifest, dataset.payload = "frozen", manifest, raw
    audit(db, principal, dataset_id, "dataset.published", manifest_digest=manifest["manifest_digest"])
    _commit(db, commit=commit)
    return _metadata(dataset)


def retire_dataset(db, principal, dataset_id):
    dataset = _editable(db, dataset_id, principal, allow_builtin=True)
    if dataset.status == "draft":
        fail(409, "DATASET_NOT_FROZEN", "只有冻结版本可以退役")
    if dataset.status == "frozen":
        dataset.status = "retired"
        audit(db, principal, dataset_id, "dataset.retired")
        _commit(db)
    return _metadata(dataset)
