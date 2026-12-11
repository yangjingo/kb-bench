"""Run an approved offline model and harness in a minimal Linux sandbox."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory, TemporaryFile

if __package__.startswith('src.'):
    from src.kb_core.bundle import SHA256
    from src.kb_core.errors import BenchmarkError
    from src.kb_core.certification import PROTOCOL, execution_proof
    from src.kb_core.identity import agent_identity, digest
else:
    from kb_core.bundle import SHA256
    from kb_core.errors import BenchmarkError
    from kb_core.certification import PROTOCOL, execution_proof
    from kb_core.identity import agent_identity, digest

from .subprocess_runner import _run_one


_MAX_ARCHIVE_SIZE = 512 * 1024 * 1024
_MAX_ROOTFS_SIZE = 2 * 1024 * 1024 * 1024
_MAX_ENTRIES = 50000
_BWRAP = "/usr/bin/bwrap"
_PRLIMIT = "/usr/bin/prlimit"


def certified_binding(config, tenant):
    """Match a tenant's request to a deployment-approved offline artifact."""
    registry = os.environ.get("KB_CERTIFIED_RUNNERS")
    if not registry or config["harness"]["adapter"] != "sandbox":
        raise BenchmarkError(5, "CERTIFIED_RUNNER_UNAVAILABLE", "当前部署没有匹配的认证隔离运行器")
    required = {"agent_config_id", "model_snapshot", "environment", "rootfs", "rootfs_sha256", "entrypoint", "tenants"}
    try:
        with Path(registry).open(encoding="utf-8") as source:
            record = json.load(source)[config["harness"]["name"]]
        if not isinstance(record, dict) or set(record) != required:
            raise ValueError
        entry = PurePosixPath(record["entrypoint"])
        if (not Path(record["rootfs"]).is_absolute()
                or not SHA256.fullmatch(record["rootfs_sha256"])
                or not entry.is_absolute() or entry == PurePosixPath("/") or ".." in entry.parts
                or str(entry) != record["entrypoint"] or "\0" in record["entrypoint"]
                or not isinstance(record["environment"], str) or not record["environment"].strip()
                or not isinstance(record["tenants"], list)
                or not all(isinstance(item, str) and item for item in record["tenants"])):
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise BenchmarkError(5, "CERTIFIED_RUNNER_UNAVAILABLE", "未找到可用的认证运行器部署记录") from None
    if (tenant not in record["tenants"] or record["agent_config_id"] != agent_identity(config)
            or record["model_snapshot"] != config["model"]["snapshot"]):
        raise BenchmarkError(5, "CERTIFIED_CONFIG_NOT_APPROVED", "租户、配置或固定模型与认证审批记录不符")
    manifest = {key: record[key] for key in required - {"rootfs", "tenants"}}
    binding = {
        "protocol": PROTOCOL, "digest": digest(manifest), "environment": record["environment"],
        "model_snapshot": record["model_snapshot"], "rootfs_sha256": record["rootfs_sha256"],
    }
    return record, binding


def _extract_verified_rootfs(record, work, heartbeat):
    rootfs = work / "rootfs"
    rootfs.mkdir()
    digest_builder = hashlib.sha256()
    total = 0
    heartbeat_at = time.monotonic()
    try:
        with Path(record["rootfs"]).open("rb") as source, TemporaryFile(dir=work) as copied:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                total += len(chunk)
                if total > _MAX_ARCHIVE_SIZE:
                    raise ValueError("archive_too_large")
                digest_builder.update(chunk)
                copied.write(chunk)
                if time.monotonic() - heartbeat_at >= 2:
                    heartbeat()
                    heartbeat_at = time.monotonic()
            if digest_builder.hexdigest() != record["rootfs_sha256"]:
                raise ValueError("rootfs_digest_mismatch")
            copied.seek(0)
            expanded = 0
            with tarfile.open(fileobj=copied, mode="r:gz") as archive:
                for index, entry in enumerate(archive, start=1):
                    expanded += entry.size
                    if index > _MAX_ENTRIES or expanded > _MAX_ROOTFS_SIZE:
                        raise ValueError("rootfs_too_large")
                    archive.extract(entry, path=rootfs, filter="data")
                    if time.monotonic() - heartbeat_at >= 2:
                        heartbeat()
                        heartbeat_at = time.monotonic()
        for name in ("dev", "proc", "tmp"):
            directory = rootfs / name
            if directory.is_symlink():
                raise ValueError("unusable_mountpoint")
            directory.mkdir(exist_ok=True)
        entry = (rootfs / record["entrypoint"].lstrip("/")).resolve(strict=True)
        if not entry.is_relative_to(rootfs) or not entry.is_file() or not os.access(entry, os.X_OK):
            raise ValueError("unusable_entrypoint")
    except (OSError, ValueError, tarfile.TarError) as error:
        raise BenchmarkError(5, "CERTIFIED_RUNTIME_INVALID", "隔离运行镜像不可用或与锁定摘要不符") from error
    return rootfs


def _sandbox_command(rootfs, entrypoint, timeout, info_fd):
    return [
        _PRLIMIT, "--as=2147483648", "--fsize=1048576", "--nofile=64", f"--cpu={timeout}", "--",
        _BWRAP, "--unshare-user", "--disable-userns", "--unshare-net", "--unshare-pid", "--unshare-ipc",
        "--unshare-uts", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        "--clearenv", "--setenv", "PATH", "/bin:/usr/bin", "--setenv", "HOME", "/tmp",
        "--ro-bind", str(rootfs), "/", "--proc", "/proc", "--dev", "/dev",
        "--size", "16777216", "--tmpfs", "/tmp", "--chdir", "/", "--info-fd", str(info_fd), "--", entrypoint,
    ]


@contextmanager
def certified_session(snapshot, heartbeat):
    if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() == 0:
        raise BenchmarkError(5, "CERTIFIED_RUNTIME_UNAVAILABLE", "认证运行器需要独立的非 root Linux 执行身份")
    if not all(Path(tool).is_file() and os.access(tool, os.X_OK) for tool in (_BWRAP, _PRLIMIT)):
        raise BenchmarkError(5, "CERTIFIED_RUNTIME_UNAVAILABLE", "Linux 执行环境缺少认证隔离工具")
    record, binding = certified_binding(snapshot["agent_config"], snapshot["tenant"])
    if binding != snapshot.get("certified_binding"):
        raise BenchmarkError(5, "CERTIFIED_RUNTIME_CHANGED", "认证运行环境与冻结计划不符")
    proof = execution_proof(snapshot)
    with TemporaryDirectory(prefix="kb-certified-") as directory:
        work = Path(directory)
        rootfs = _extract_verified_rootfs(record, work, heartbeat)

        def answer(task, repeat, beat, *, knowledge_context=None):
            seeds = snapshot.get("repeat_seeds", [])
            payload = {
                "task": task, "repeat_index": repeat, "seed": seeds[repeat - 1] if seeds else None,
                "budget": {"timeout_s": snapshot["timeout_s"], "trial_token_limit": snapshot["budget"].get("trial_token_limit")},
            }
            if knowledge_context is not None:
                payload["knowledge_context"] = knowledge_context
            with TemporaryFile(dir=work) as info:
                fd = info.fileno()
                argv = _sandbox_command(rootfs, record["entrypoint"], snapshot["timeout_s"], fd)
                try:
                    row = _run_one(argv, {}, work, payload, timeout=snapshot["timeout_s"], heartbeat=beat,
                                   pass_fds=(fd,))
                except BenchmarkError as error:
                    if error.code in {"RUNNER_TIMEOUT", "RUNNER_INVALID_OUTPUT"} and _namespace_started(info):
                        error.execution_proof = proof
                    raise
                if not _namespace_started(info):
                    raise BenchmarkError(5, "CERTIFIED_RUNTIME_UNAVAILABLE", "无法确认当前 Trial 的 Linux 隔离环境")
                return {**row, "execution_proof": proof}

        yield answer


def _namespace_started(info):
    try:
        info.seek(0)
        status = json.loads(info.read(4096))
        return type(status.get("child-pid")) is int and status["child-pid"] > 0
    except (ValueError, TypeError, AttributeError):
        return False
