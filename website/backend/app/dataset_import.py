"""Synchronize complete, on-disk dataset packages into the existing registry."""

import io
import json
import os
from pathlib import Path, PurePosixPath
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from src.kb_core.bundle import (
    ARTIFACT_MAX_BYTES, ARTIFACT_PACKAGE_MAX_BYTES, ARTIFACT_PATH, json_bytes, manifest_files, sha256_file,
)
from src.kb_core.identity import digest

from . import dataset_service as datasets
from .auth import require_local_admin
from .datasets_api import BulkInput, DatasetAttribution, DatasetDraft, StrictBody, TaskInput
from .db import get_db
from .evaluation_auth import Principal, fail
from .evaluation_knowledge import SHA256_PATTERN
from .models import AdminAccount, DatasetVersion


router = APIRouter(prefix="/api/auth/datasets")
DEFAULT_ROOT = Path(__file__).resolve().parents[3] / "datasets"
QUESTIONS = "public/evalset.jsonl"
GRADING = "private/grading.jsonl"
INSTRUCTIONS = "public/instruction.md"
BATCH_SIZE = 2000


class PackageFile(StrictBody):
    path: str = Field(min_length=1)
    size: int = Field(ge=1)
    sha256: str = Field(pattern=SHA256_PATTERN)


class PackageManifest(DatasetDraft):
    schema_version: Literal["dataset_directory/v1"]
    submission_kind: Literal["answer", "artifact"] = "answer"
    task_count: int = Field(ge=1)
    files: list[PackageFile] = Field(min_length=1)
    attribution: DatasetAttribution | None = None


class SyncItem(BaseModel):
    directory: str
    dataset_id: str | None = None
    status: Literal["imported", "unchanged", "error"]
    message: str | None = None


class SyncResponse(BaseModel):
    items: list[SyncItem]


class PackageError(ValueError):
    pass


def _package_file(package: Path, name: str) -> Path:
    path = PurePosixPath(name)
    if (len(path.parts) < 2 or path.parts[0] not in {"public", "private"} or ".." in path.parts
            or path.as_posix() != name or "\\" in name or ":" in name or any(char < " " for char in name)):
        raise PackageError("文件路径必须位于题包的 public/ 或 private/ 下")
    try:
        file = (package / path).resolve()
    except RuntimeError:
        raise PackageError("清单包含无法解析的文件路径") from None
    if not file.is_relative_to(package) or not file.is_file():
        raise PackageError("清单中的文件缺失或指向题包外部")
    return file


def _package_files(package: Path, manifest: PackageManifest) -> dict[str, bytes]:
    entries = {entry.path: entry for entry in manifest.files}
    if len(entries) != len(manifest.files):
        raise PackageError("清单包含重复的文件路径")
    if not {QUESTIONS, GRADING, INSTRUCTIONS} <= entries.keys() or not any(
        name.startswith("public/examples/") for name in entries
    ):
        raise PackageError("清单需包含公开题目、作答说明、提交示例和私有评分文件")
    contents = {}
    artifact = manifest.submission_kind == "artifact"
    if artifact and sum(entry.size for name, entry in entries.items() if name.startswith("public/")) > ARTIFACT_PACKAGE_MAX_BYTES:
        raise PackageError("公开产物题包超过 2 MiB")
    for name, entry in entries.items():
        file = _package_file(package, name)
        if file.stat().st_size != entry.size:
            raise PackageError(f"{name} 的字节数与清单不一致")
        expected = artifact and name.startswith("private/tasks/") and name.endswith("/expected.json")
        if expected and entry.size > ARTIFACT_MAX_BYTES:
            raise PackageError("参考产物超出文件大小限制")
        if name in (QUESTIONS, GRADING) or expected or artifact and name.startswith("public/"):
            with file.open("rb") as source:
                data = source.read(entry.size + 1)
            file_digest = datasets.bytes_digest(data)
            contents[name] = data
        else:
            file_digest = sha256_file(file)
        if file_digest != entry.sha256:
            raise PackageError(f"{name} 的 SHA-256 与清单不一致")
    return contents


def _records(contents: bytes, name: str) -> dict[str, tuple[int, dict]]:
    records = {}
    for number, line in enumerate(contents.decode("utf-8-sig").split("\n"), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            raise PackageError(f"{name} 第 {number} 行不是有效的 JSON") from None
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            raise PackageError(f"{name} 第 {number} 行缺少题目 ID")
        if row["id"] in records:
            raise PackageError(f"{name} 第 {number} 行的题目 ID 重复")
        records[row["id"]] = number, row
    return records


def _package_tasks(contents: dict[str, bytes], task_count: int, *, artifact=False) -> list[TaskInput]:
    questions = _records(contents[QUESTIONS], "公开题目")
    grading = _records(contents[GRADING], "私有评分")
    if questions.keys() != grading.keys():
        raise PackageError("公开题目和私有评分的题目 ID 必须一一对应")
    tasks = []
    for task_id, (number, question) in questions.items():
        grading_number, reference = grading[task_id]
        if question.keys() & {"golden", "rules"}:
            raise PackageError(f"公开题目第 {number} 行包含私有答案或规则")
        if artifact:
            expected = f"private/tasks/{task_id}/expected.json"
            contract = f"public/tasks/{task_id}/submission.json"
            if (reference.get("expected") != expected or reference.get("artifact") != ARTIFACT_PATH
                    or expected not in contents or contract not in contents or question.get("format") != "structured"):
                raise PackageError("产物题需声明交付文件、结构和清单中的私有参考 JSON")
            try:
                delivery = json.loads(contents[contract])
                output = delivery["output"]
                if (delivery["task_id"] != task_id or delivery["kind"] != "artifact"
                        or output["path"] != ARTIFACT_PATH or output["media_type"] != "application/json"
                        or output["max_bytes"] != ARTIFACT_MAX_BYTES
                        or json.loads(contents[f"public/tasks/{task_id}/{output['schema']}"]) != question.get("output_schema")):
                    raise ValueError
                reference = {"id": task_id, "golden": {"answer": json.loads(contents[expected])},
                             "rules": {"kind": "schema_match", "schema": question.get("output_schema")}}
            except (KeyError, TypeError, ValueError):
                raise PackageError("产物交付约定或参考 JSON 无法通过校验") from None
        elif reference.keys() != {"id", "golden", "rules"}:
            raise PackageError(f"私有评分第 {grading_number} 行须包含 id、golden 和 rules")
        try:
            tasks.append(TaskInput.model_validate({**question, **reference}))
        except ValidationError:
            raise PackageError(f"公开题目第 {number} 行或私有评分第 {grading_number} 行的字段不符合模板") from None
    if sum(task.status == "ACCEPTED" for task in tasks) != task_count:
        raise PackageError("清单题数与 ACCEPTED 题目数不一致")
    return tasks


def _public_package(payload, contents):
    entries = [entry for entry in payload["files"] if entry["path"].startswith("public/")]
    public_manifest = {**payload, "files": entries}
    try:
        manifest_files(public_manifest)
    except ValueError as error:
        raise PackageError(str(error)) from None
    output = io.BytesIO()
    with ZipFile(output, "w") as bundle:
        bundle.writestr(ZipInfo("manifest.json"), json_bytes(public_manifest), compress_type=ZIP_DEFLATED)
        for entry in entries:
            path = entry["path"]
            bundle.writestr(ZipInfo(path), contents[path], compress_type=ZIP_DEFLATED)
    return output.getvalue()


def _sync_package(db: Session, principal: Principal, package: Path, manifest: PackageManifest,
                  dataset_id: str) -> Literal["imported", "unchanged"]:
    artifact = manifest.submission_kind == "artifact"
    if artifact and (manifest.visibility != "public" or manifest.task_count != 1 or manifest.repeat != 1
                     or manifest.regression_tasks or manifest.repeat_seeds or manifest.knowledge_snapshot):
        raise PackageError("产物评测只支持公开单题和一次外部提交")
    contents = _package_files(package, manifest)
    # Keep the directory digest stable for packages imported before attribution was supported.
    payload = manifest.model_dump(mode="json", exclude={"attribution"} if manifest.attribution is None else None)
    payload["files"].sort(key=lambda entry: entry["path"])
    package_digest = digest(payload)
    existing = db.get(DatasetVersion, dataset_id)
    if existing is not None:
        if existing.tenant == principal.tenant and existing.profile_config.get("directory_digest") == package_digest:
            return "unchanged"
        raise PackageError("该评测集版本已登记，请使用新版本号")

    tasks = _package_tasks(contents, manifest.task_count, artifact=artifact)
    if artifact and len(tasks) != 1:
        raise PackageError("产物题包只能包含一道题")
    public_package = _public_package(payload, contents) if artifact else None
    datasets.create_dataset(db, principal, manifest, commit=False)
    row = db.get(DatasetVersion, dataset_id)
    profile = {**row.profile_config, "directory_digest": package_digest}
    if "attribution" in payload:
        profile["attribution"] = payload["attribution"]
    row.profile_config = profile
    for start in range(0, len(tasks), BATCH_SIZE):
        batch = BulkInput(tasks=tasks[start:start + BATCH_SIZE])
        datasets.import_tasks(db, principal, dataset_id, batch, commit=False)
    datasets.publish_dataset(db, principal, dataset_id, public_package=public_package)
    return "imported"


def sync_dataset_directory(db: Session, principal: Principal, root: Path) -> list[SyncItem]:
    try:
        root = root.resolve()
        packages = sorted(root.glob("*/manifest.json")) if root.is_dir() else None
    except (OSError, RuntimeError):
        packages = None
    if packages is None:
        fail(409, "DATASET_DIRECTORY_UNAVAILABLE", "无法读取数据集目录，请检查部署挂载")

    results = []
    for manifest_path in packages:
        package = manifest_path.parent
        if package.name.startswith("."):
            continue
        dataset_id = None
        try:
            if package.is_symlink() or manifest_path.is_symlink() or not manifest_path.is_file():
                raise PackageError("题包目录和 manifest.json 须为普通目录和文件")
            package = package.resolve()
            if package.parent != root:
                raise PackageError("题包目录必须位于配置的数据集目录下")
            try:
                manifest = PackageManifest.model_validate_json(manifest_path.read_bytes())
            except ValidationError:
                raise PackageError("manifest.json 字段不符合数据集题包模板") from None
            dataset_id = f"{manifest.track}@{manifest.version}"
            status = _sync_package(db, principal, package, manifest, dataset_id)
            results.append(SyncItem(directory=package.name, dataset_id=dataset_id, status=status))
        except (OSError, UnicodeError, PackageError, HTTPException, RecursionError) as error:
            db.rollback()
            message = "无法读取题包，或 JSONL 内容不是有效的 UTF-8"
            if isinstance(error, PackageError):
                message = str(error)
            elif isinstance(error, HTTPException):
                message = error.detail["message"]
            results.append(SyncItem(directory=package.name, dataset_id=dataset_id, status="error", message=message))
    return results


@router.post("/sync")
def sync_datasets(db: Session = Depends(get_db), admin: AdminAccount = Depends(require_local_admin)) -> SyncResponse:
    principal = Principal(admin.tenant, f"admin:{admin.username}", frozenset({"dataset:publish"}), "session")
    root = Path(os.environ.get("KB_DATASET_ROOT") or DEFAULT_ROOT)
    return SyncResponse(items=sync_dataset_directory(db, principal, root))
