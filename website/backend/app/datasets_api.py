"""HTTP endpoints for the dataset registry."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, HttpUrl
from typing_extensions import NotRequired, TypedDict

from . import dataset_service as datasets
from .db import get_db
from .evaluation_auth import authenticate, operation_id


router = APIRouter(prefix="/api/v2", generate_unique_id_function=operation_id)


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DatasetAttribution(StrictBody):
    credit: str = Field(min_length=1, max_length=300)
    source_url: HttpUrl
    license: str = Field(min_length=1, max_length=80)
    license_url: HttpUrl
    changes: str = Field(min_length=1, max_length=500)


class DatasetDraft(StrictBody):
    track: str = Field(pattern=datasets.COMPONENT)
    version: str = Field(pattern=datasets.COMPONENT)
    source_revision: str = Field(min_length=1, max_length=128)
    visibility: Literal["public", "hidden"] = "public"
    smoke_count: int = Field(default=5, ge=1, le=100)
    regression_tasks: list[Annotated[str, Field(pattern=datasets.TASK_ID)]] = Field(default_factory=list, max_length=1000)
    regression_max_drop_bps: int = Field(default=0, ge=0, le=10000, strict=True)
    repeat: int = Field(default=1, ge=1, le=5)
    repeat_seeds: list[Annotated[int, Field(ge=0, le=4294967295)]] = Field(default_factory=list, max_length=5)
    trial_timeout_s: int = Field(default=150, ge=1, le=300)
    trial_token_limit: int | None = Field(default=None, ge=1, le=1000000)
    # Retain the null key in v1 directory and profile digests for existing packages.
    knowledge_snapshot: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$",
                                            description="仅兼容旧版空字段，请省略或传 null。",
                                            json_schema_extra={"deprecated": True})


class TaskInput(StrictBody):
    id: str = Field(pattern=datasets.TASK_ID)
    status: Literal["ACCEPTED", "DRAFT", "REJECTED"] = "ACCEPTED"
    question: str = Field(min_length=1, max_length=32000)
    difficulty: Literal["L1", "L2", "L3", "L4", "L5"]
    question_type: str = Field(min_length=1, max_length=80)
    domain: str = Field(default="", max_length=120)
    tags: list[str] = Field(default_factory=list, max_length=100)
    format: Literal["single", "multi", "boolean", "short_answer", "numeric", "structured", "set"] = "short_answer"
    options: dict[str, str] = Field(default_factory=dict, max_length=26)
    output_schema: dict | None = None
    evidence_policy: Literal["none", "cite_source"] = Field(
        default="none", description="新题目使用 none。引用 ID 可通过 golden.citations 单独核对。")
    golden: dict
    rules: dict


class BulkInput(StrictBody):
    tasks: list[TaskInput] = Field(min_length=1, max_length=2000)


class OverviewDataset(BaseModel):
    dataset_id: str
    track: str
    version: str
    status: Literal["frozen", "retired"]
    task_count: int
    attribution: DatasetAttribution | None = None


class OverviewCount(BaseModel):
    difficulty: str
    question_type: str
    count: int


class OverviewOption(BaseModel):
    label: str
    text: str


class OverviewExample(BaseModel):
    id: str
    question: str
    difficulty: str
    question_type: str
    format: str
    options: dict[str, str] | list[OverviewOption] | None = None
    output_schema: dict | None = None


class DatasetOverview(BaseModel):
    dataset: OverviewDataset
    distribution: list[OverviewCount]
    examples: list[OverviewExample]


class DatasetProfile(TypedDict):
    profile: str
    modes: list[Literal["external"]]


class DatasetListItem(TypedDict):
    dataset_id: str
    track: str
    version: str
    status: Literal["draft", "frozen", "retired"]
    visibility: Literal["public", "hidden"]
    profiles: list[DatasetProfile]
    task_count: NotRequired[int]
    dataset_digest: NotRequired[str]
    builtin: NotRequired[bool]
    file_sha256: NotRequired[str]
    scoring_rules_digest: NotRequired[str]
    knowledge_snapshot: NotRequired[str]
    attribution: NotRequired[DatasetAttribution]
    submission_kind: NotRequired[Literal["artifact"]]


class DatasetPage(TypedDict):
    items: list[DatasetListItem]
    next_cursor: str | None


# Document the existing projection without injecting defaults into partial records.
@router.get("/datasets", responses={200: {"model": DatasetPage}})
def list_datasets(response: Response, track: str = "", status: str = "", cursor: str = "",
                  limit: int = Query(50, ge=1, le=200), owned: bool = False,
                  db=Depends(get_db), principal=Depends(authenticate)):
    if owned:
        response.headers["Cache-Control"] = "private, no-store"
    return datasets.list_datasets(db, principal, track=track, status=status, cursor=cursor, limit=limit, owned=owned)


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    return datasets.dataset_record(db, dataset_id, principal)[0]


@router.get("/datasets/{dataset_id}/manifest")
def dataset_manifest(dataset_id: str, request: Request, response: Response,
                     db=Depends(get_db), principal=Depends(authenticate)):
    info, _ = datasets.dataset_record(db, dataset_id, principal)
    package = info.get("submission_kind") == "artifact"
    manifest, _ = datasets.query_download(db, principal, dataset_id, package=package)
    response.headers["Cache-Control"] = "no-store"
    url = str(request.url_for("download_task_package" if package else "download_evalset", dataset_id=dataset_id))
    return {"manifest": manifest, "manifest_digest": manifest["manifest_digest"],
            "download_urls": {manifest["files"][0]["path"]: url}}


@router.get("/datasets/{dataset_id}/files/task.zip", name="download_task_package", response_class=Response,
            responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
def download_task_package(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    manifest, raw = datasets.query_download(db, principal, dataset_id, package=True)
    return Response(raw, media_type="application/zip", headers={
        "Content-Disposition": 'attachment; filename="task.zip"', "Cache-Control": "no-store",
        "ETag": f'"{manifest["files"][0]["sha256"]}"',
    })


@router.get("/datasets/{dataset_id}/files/evalset.jsonl", name="download_evalset")
def download_evalset(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    manifest, raw = datasets.query_download(db, principal, dataset_id)
    file_digest = manifest["files"][0]["sha256"]
    return Response(raw, media_type="application/x-ndjson", headers={"ETag": f'"{file_digest}"', "Cache-Control": "no-store"})


@router.get("/datasets/{dataset_id}/tasks")
def dataset_tasks(dataset_id: str, cursor: str = "", limit: int = Query(50, ge=1, le=200),
                  db=Depends(get_db), principal=Depends(authenticate)):
    return datasets.dataset_tasks(db, principal, dataset_id, cursor=cursor, limit=limit)


@router.get("/datasets/{dataset_id}/overview", response_model_exclude_none=True)
def get_dataset_overview(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)) -> DatasetOverview:
    return datasets.dataset_overview(db, principal, dataset_id)


@router.post("/datasets", status_code=201)
def create_dataset(body: DatasetDraft, db=Depends(get_db), principal=Depends(authenticate)):
    return datasets.create_dataset(db, principal, body)


@router.post("/datasets/{dataset_id}/tasks/bulk")
def import_tasks(dataset_id: str, body: BulkInput, db=Depends(get_db), principal=Depends(authenticate)):
    return datasets.import_tasks(db, principal, dataset_id, body)


@router.post("/datasets/{dataset_id}/publish")
def publish_dataset(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    return datasets.publish_dataset(db, principal, dataset_id)


@router.post("/datasets/{dataset_id}/retire")
def retire_dataset(dataset_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    return datasets.retire_dataset(db, principal, dataset_id)
