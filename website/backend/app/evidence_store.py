"""Tenant-scoped, content-addressed storage for sealed evidence bundles."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from src.bench_cli.artifacts import manifest_digest
from src.bench_cli.transport import json_bytes


_SHA256 = re.compile(r"[a-f0-9]{64}")
_DEFAULT_ROOT = Path(__file__).resolve().parents[1] / ".kb-artifacts"


class EvidenceUnavailable(Exception):
    """The stored object is missing or disagrees with its sealed metadata."""


def sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def object_path(tenant: str, digest: str) -> Path:
    if not _SHA256.fullmatch(digest):
        raise EvidenceUnavailable("invalid artifact digest")
    root = Path(os.environ.get("KB_ARTIFACT_ROOT") or _DEFAULT_ROOT)
    tenant_namespace = sha256(tenant.encode("utf-8"))
    return root / tenant_namespace / digest[:2] / (digest + ".zip")


def read_object(tenant: str, digest: str, size: int) -> bytes:
    path = object_path(tenant, digest)
    try:
        with path.open("rb") as source:
            data = source.read(size + 1)
    except OSError as error:
        raise EvidenceUnavailable("sealed artifact cannot be opened") from error
    if len(data) != size or sha256(data) != digest:
        raise EvidenceUnavailable("sealed artifact differs from its digest")
    return data


def complete_duration_ms(durations, minimum_count):
    durations = list(durations)
    if not durations or len(durations) < minimum_count or any(type(ms) is not int or ms < 0 for ms in durations):
        return None
    return sum(durations)


def bundle_duration_ms(rows, expected_trials):
    def duration(row):
        metrics = row.get("metrics")
        if row.get("execution_attempt", 1) == 1 and isinstance(metrics, dict):
            return metrics.get("latency_ms")
        return None

    return complete_duration_ms((duration(row) for row in rows), expected_trials)


@lru_cache(maxsize=512)
def archived_bundle_duration_ms(tenant, digest, size, expected_trials):
    with ZipFile(io.BytesIO(read_object(tenant, digest, size))) as archive:
        with archive.open("results.jsonl") as source:
            return bundle_duration_ms((json.loads(line) for line in source if line.strip()), expected_trials)


def seal_object(tenant: str, data: bytes) -> str:
    digest = sha256(data)
    path = object_path(tenant, digest)
    try:
        if path.exists():
            read_object(tenant, digest, len(data))
            return digest
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(prefix=".staging-", dir=path.parent, delete=False) as staged:
            staging = Path(staged.name)
            try:
                staged.write(data)
                staged.flush()
                os.fsync(staged.fileno())
                staged.close()
                try:
                    os.link(staging, path)
                except FileExistsError:
                    read_object(tenant, digest, len(data))
            finally:
                staged.close()
                staging.unlink(missing_ok=True)
    except OSError as error:
        raise EvidenceUnavailable("unable to seal artifact") from error
    return digest


def managed_bundle(snapshot, results, attempts):
    files = {
        "config.json": json_bytes({"plan_id": snapshot["plan_id"], "agent_config": snapshot["agent_config"]}),
        "results.jsonl": b"".join(json_bytes(row) + b"\n" for row in results),
    }
    if attempts:
        files["traces/attempts.jsonl"] = b"".join(json_bytes(row) + b"\n" for row in attempts)
    manifest = {
        "schema_version": "bundle/v2", "plan_id": snapshot["plan_id"], "dataset_digest": snapshot["dataset_digest"],
        "files": [{"path": path, "size": len(data), "sha256": sha256(data)} for path, data in files.items()],
    }
    manifest["manifest_digest"] = manifest_digest(manifest)
    archive = io.BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        for path, data in files.items():
            bundle.writestr(ZipInfo(path), data, compress_type=ZIP_DEFLATED)
        bundle.writestr(ZipInfo("manifest.json"), json_bytes(manifest), compress_type=ZIP_DEFLATED)
    return archive.getvalue(), manifest
