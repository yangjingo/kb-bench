"""Local validation and transfer of KB-Bench manifests and evidence bundles."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

from .transport import CliError, json_bytes, open_http

if __package__.startswith('src.'):
    from src.kb_core import bundle as bundle_protocol
    from src.kb_core.bundle import BUNDLE_CONTEXT_FIELDS, QUERY_FIELDS, SHA256, answer_content_digest, sha256_file as sha256
    from src.kb_core.trace_protocol import CLIENT_TRACE_PATH, trace_attempt, trace_records
else:
    from kb_core import bundle as bundle_protocol
    from kb_core.bundle import BUNDLE_CONTEXT_FIELDS, QUERY_FIELDS, SHA256, answer_content_digest, sha256_file as sha256
    from kb_core.trace_protocol import CLIENT_TRACE_PATH, trace_attempt, trace_records


def read_object(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise CliError(2, "INVALID_JSON", f"{path.name} 不是有效 JSON",
                       details={"file": str(path), "line": error.lineno, "column": error.colno}) from None
    except UnicodeError:
        raise CliError(2, "INVALID_ENCODING", f"{path.name} 必须使用 UTF-8",
                       details={"file": str(path)}) from None
    if not isinstance(value, dict):
        raise CliError(2, "INVALID_FORMAT", f"{path.name} 应为 JSON 对象")
    return value


def write_bundle_manifest(root, plan_id, dataset_digest, files, *, plan=None):
    entries = [{"path": name, "size": (root / name).stat().st_size, "sha256": sha256(root / name)}
               for name in files]
    manifest = {
        "schema_version": "bundle/v2", "plan_id": plan_id, "dataset_digest": dataset_digest, "files": entries,
    }
    if plan:
        manifest.update({field: plan[field] for field in BUNDLE_CONTEXT_FIELDS if field in plan})
    try:
        with (root / "results.jsonl").open("rb") as source:
            manifest["content_digest"] = answer_content_digest(json.loads(line) for line in source)
    except (ValueError, KeyError, TypeError, RecursionError):
        # The bundle validator reports malformed Trial rows with line numbers.
        pass
    (root / "manifest.json").write_bytes(json_bytes(manifest))


def trace_secrets(*extra):
    names = ("KB_API_TOKEN", "VERIFY_LM_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY")
    values = {*extra, *(os.environ.get(name) for name in names)}
    return tuple(sorted((item for item in values if item and item.strip()), key=len, reverse=True))


def _read_traces(path, attempts, *, secrets=None):
    try:
        with path.open("rb") as source:
            return trace_records(source, attempts, secrets=secrets)
    except ValueError as error:
        raise CliError(2, "INVALID_TRACE", "Trace 文件未通过校验", details={"issue": str(error)}) from None


def prepare_bundle(results, plan_path, destination, *, trace_path=None, secrets=()):
    plan = read_object(plan_path)
    if "ok" in plan:
        plan = plan.get("data") if plan["ok"] is True else None
    if not isinstance(plan, dict):
        raise CliError(2, "INVALID_PLAN", "计划文件必须是成功创建的冻结计划")
    plan_id, digest, config = plan.get("plan_id"), plan.get("dataset_digest"), plan.get("agent_config")
    if (not isinstance(plan_id, str) or not plan_id or not isinstance(digest, str)
            or not SHA256.fullmatch(digest) or not isinstance(config, dict)):
        raise CliError(2, "INVALID_PLAN", "计划文件缺少 plan_id、dataset_digest 或 agent_config")
    artifact = plan.get("submission_kind") == "artifact"
    if not results.is_file():
        raise CliError(4, "RESULTS_NOT_FOUND", "请提供可读取的产物文件" if artifact else "请提供可读取的逐题结果 JSONL 文件",
                       details={"file": str(results)})
    if artifact and trace_path is not None:
        raise CliError(2, "INVALID_ARGUMENT", "单题产物证据束只接受交付文件")
    if destination.exists() or destination.is_symlink():
        raise CliError(5, "DESTINATION_EXISTS", "证据目录已存在", details={"path": str(destination)})
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / "bundle"
        staged.mkdir()
        (staged / "config.json").write_bytes(json_bytes({"plan_id": plan_id, "agent_config": config}))
        files = ["config.json", "results.jsonl"]
        if artifact:
            artifact_path = bundle_protocol.ARTIFACT_PATH
            tasks = plan.get("tasks")
            if (not isinstance(tasks, list) or len(tasks) != 1 or not isinstance(tasks[0], dict)
                    or not isinstance(tasks[0].get("id"), str) or plan.get("expected_trials") != 1
                    or plan.get("artifact") != {"version": bundle_protocol.ARTIFACT_VERIFIER, "path": artifact_path,
                                                "max_bytes": bundle_protocol.ARTIFACT_MAX_BYTES}):
                raise CliError(2, "INVALID_PLAN", "需要受支持的单题产物计划")
            with results.open("rb") as source:
                raw = source.read(bundle_protocol.ARTIFACT_MAX_BYTES + 1)
            if not 0 < len(raw) <= bundle_protocol.ARTIFACT_MAX_BYTES:
                raise CliError(2, "INVALID_ARTIFACT_SIZE", "产物文件应在 1 到 65536 字节之间")
            output = staged / artifact_path
            output.parent.mkdir()
            output.write_bytes(raw)
            files.append(artifact_path)
            row = {"task_id": tasks[0]["id"], "repeat_index": 1, "execution_attempt": 1, "status": "completed",
                   "output": {"answer": {"path": artifact_path, "sha256": hashlib.sha256(raw).hexdigest()}}}
            (staged / "results.jsonl").write_bytes(json_bytes(row) + b"\n")
        else:
            copyfile(results, staged / "results.jsonl")
        write_bundle_manifest(staged, plan_id, digest, files, plan=plan)
        if trace_path is not None:
            # Validate Trial rows before using their attempt identities.
            validate_bundle(staged, plan_id)
            with (staged / "results.jsonl").open("rb") as source:
                attempts = {trace_attempt(json.loads(line)) for line in source}
            traces = _read_traces(trace_path, attempts, secrets=secrets)
            output = staged / CLIENT_TRACE_PATH
            output.parent.mkdir()
            with output.open("wb") as target:
                for record in traces.values():
                    target.write(json_bytes(record) + b"\n")
            files.append(CLIENT_TRACE_PATH)
            write_bundle_manifest(staged, plan_id, digest, files, plan=plan)
        _, _, summary = validate_bundle(staged, plan_id)
        staged.rename(destination)
    return {"bundle": str(destination), **summary, "expected_trials": plan.get("expected_trials")}


def manifest_digest(manifest):
    try:
        return bundle_protocol.manifest_digest(manifest)
    except bundle_protocol.ManifestError as error:
        raise CliError(5, error.code, str(error)) from None


def manifest_files(manifest):
    try:
        return bundle_protocol.manifest_files(manifest)
    except bundle_protocol.ManifestError as error:
        raise CliError(2, error.code, str(error)) from None


def validate_bundle(path, plan_id=None):
    root = path.resolve(strict=True)
    if not root.is_dir():
        raise CliError(2, "INVALID_BUNDLE", "BUNDLE 应为包含 manifest.json 的目录")
    manifest_path = root / "manifest.json"
    if not manifest_path.resolve(strict=True).is_relative_to(root):
        raise CliError(2, "INVALID_BUNDLE", "manifest 必须位于证据目录内")
    manifest = read_object(manifest_path)
    if plan_id is None:
        plan_id = manifest.get("plan_id")
        if not isinstance(plan_id, str) or not plan_id.strip():
            raise CliError(2, "INVALID_BUNDLE", "manifest 需要有效的 plan_id")
    if manifest.get("plan_id") != plan_id:
        raise CliError(5, "PLAN_MISMATCH", "证据束的 plan_id 与 --plan 不一致")
    dataset_digest = manifest.get("dataset_digest")
    if not isinstance(dataset_digest, str) or not SHA256.fullmatch(dataset_digest):
        raise CliError(2, "INVALID_BUNDLE", "manifest 需要有效的 dataset_digest")
    files = manifest_files(manifest)
    paths = {entry["path"] for entry in files}
    if not {"config.json", "results.jsonl"} <= paths:
        raise CliError(2, "INVALID_BUNDLE", "manifest 必须包含 config.json 和 results.jsonl")
    for entry in files:
        name = entry["path"]
        file = (root / name).resolve(strict=True)
        if not file.is_relative_to(root) or not file.is_file():
            raise CliError(2, "INVALID_BUNDLE", f"证据文件超出目录或无法读取：{name}")
        if file.stat().st_size != entry["size"] or sha256(file) != entry["sha256"]:
            raise CliError(5, "FILE_DIGEST_MISMATCH", f"证据文件大小或摘要不符：{name}")
    config = read_object(root / "config.json")
    if config.get("plan_id", plan_id) != plan_id:
        raise CliError(5, "PLAN_MISMATCH", "config.json 的 plan_id 与 --plan 不一致")
    trials = set()
    attempts = set()
    rows = []
    failed_tasks = []
    errors = []
    error_count = 0
    with (root / "results.jsonl").open("rb") as source:
        for number, line in enumerate(source, 1):
            try:
                row = json.loads(line.decode("utf-8"))
            except UnicodeError:
                raise CliError(2, "INVALID_ENCODING", "results.jsonl 必须使用 UTF-8",
                               details={"file": "results.jsonl", "line": number}) from None
            except ValueError:
                row = None
            issue = _trial_issue(row, trials)
            if issue:
                error_count += 1
                if len(errors) < 100:
                    errors.append({"line": number, "code": issue})
            else:
                rows.append(row)
                attempts.add(trace_attempt(row))
                if row["status"] != "completed":
                    failed_tasks.append({key: row[key] for key in ("task_id", "repeat_index", "execution_attempt", "status")})
    if error_count:
        raise CliError(2, "INVALID_TRIALS", "results.jsonl 存在无效的 Trial",
                       details={"file": "results.jsonl", "error_count": error_count, "issues": errors})
    try:
        content_digest = answer_content_digest(rows)
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise CliError(2, "INVALID_TRIALS", "答卷内容无法生成稳定摘要") from None
    if manifest.get("content_digest", content_digest) != content_digest:
        raise CliError(5, "CONTENT_DIGEST_MISMATCH", "答卷内容摘要与 manifest 不符")
    report = {
        "plan_id": plan_id,
        "manifest_digest": manifest_digest(manifest),
        "content_digest": content_digest,
        "dataset_digest": dataset_digest,
        "files": len(files),
        "trials": len(trials),
        "failed_tasks": failed_tasks,
        **{field: manifest.get(field) for field in BUNDLE_CONTEXT_FIELDS},
        **_trial_metrics(rows),
    }
    if CLIENT_TRACE_PATH in paths:
        records = _read_traces(root / CLIENT_TRACE_PATH, attempts)
        report["trace_attempts"] = len(records)
        report["trace_steps"] = sum(len(record["steps"]) for record in records.values())
    return root, manifest, report


def _trial_metrics(rows):
    detail = []
    for row in rows:
        metrics = row.get("metrics")
        if not isinstance(metrics, dict):
            metrics = {}
        counts = {}
        for field in ("latency_ms", "input_tokens", "output_tokens"):
            value = metrics.get(field)
            counts[field] = value if type(value) is int and value >= 0 else None
        detail.append({**{field: row[field] for field in ("task_id", "repeat_index", "execution_attempt")},
                       "duration_ms": counts.get("latency_ms"), "input_tokens": counts.get("input_tokens"),
                       "output_tokens": counts.get("output_tokens")})
    durations = [trial["duration_ms"] for trial in detail if trial["duration_ms"] is not None]
    usage = {}
    for field in ("input_tokens", "output_tokens"):
        values = [trial[field] for trial in detail if trial[field] is not None]
        usage[field] = sum(values) if values else None
        usage[field + "_observed_trials"] = len(values)
    return {"trial_metrics": detail,
            "total_duration_ms": sum(durations) if detail and len(durations) == len(detail) else None,
            "duration_observed_trials": len(durations), "token_usage": usage}


def _trial_issue(row, trials):
    if not isinstance(row, dict):
        return "INVALID_JSON_OBJECT"
    task_id, repeat = row.get("task_id"), row.get("repeat_index")
    attempt = row.get("execution_attempt")
    if (not isinstance(task_id, str) or not task_id.strip() or type(repeat) is not int or repeat < 1
            or type(attempt) is not int or attempt < 1 or not isinstance(row.get("status"), str)
            or not row["status"] or (row["status"] == "completed" and not isinstance(row.get("output"), dict))):
        return "INVALID_TRIAL"
    key = (task_id, repeat)
    if key in trials:
        return "DUPLICATE_TRIAL"
    trials.add(key)
    return None


def upload_bundle(api, path, plan_id, *, validation_only, key=None):
    root, manifest, summary = validate_bundle(path, plan_id)
    identity = {name: summary[name] for name in ("plan_id", "manifest_digest")}
    if not validation_only and key is None:
        key = "bundle-" + hashlib.sha256(json_bytes(identity)).hexdigest()
    with TemporaryDirectory() as directory:
        archive = Path(directory) / "bundle.zip"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr(ZipInfo("manifest.json"), json_bytes(manifest), compress_type=ZIP_DEFLATED)
            for entry in manifest["files"]:
                _archive_file(bundle, root, entry)
        size = archive.stat().st_size
        slot = api.post("/submission-uploads", {
            **identity, "size": size, "sha256": sha256(archive), "content_type": "application/zip",
        }, key=f"{key}:upload" if key else None)
        url, upload_id = slot.get("upload_url"), slot.get("upload_id")
        if not isinstance(url, str) or not isinstance(upload_id, str) or not upload_id:
            raise CliError(7, "INVALID_RESPONSE", "上传槽缺少 upload_id 或 upload_url")
        headers = slot.get("headers", {})
        method = slot.get("method", "PUT")
        if method not in {"PUT", "POST"} or not isinstance(headers, dict):
            raise CliError(7, "INVALID_RESPONSE", "上传槽未提供可用的上传协议")
        with archive.open("rb") as source:
            with open_http(url, method, data=source, headers={
                "Content-Type": "application/zip", **headers, "Content-Length": str(size),
            }, timeout=api.timeout):
                pass
        reference = {**identity, "upload_id": upload_id}
        verified = api.post("/submissions/validate", reference, key=f"{key}:validate" if key else None)
        if verified.get("valid") is not True:
            raise CliError(2, "BUNDLE_REJECTED", "服务端未确认该证据束有效", details=verified)
        if validation_only:
            return verified
        submitted = api.post("/submissions", reference, key=key)
        return {**identity, "dataset_digest": summary["dataset_digest"], **submitted}


def _archive_file(bundle, root, entry):
    name = entry["path"]
    file = (root / name).resolve(strict=True)
    if not file.is_relative_to(root):
        raise CliError(2, "INVALID_BUNDLE", f"证据文件超出目录：{name}")
    info = ZipInfo(name)
    info.compress_type = ZIP_DEFLATED
    info.file_size = entry["size"]
    with file.open("rb") as source, bundle.open(info, "w") as target:
        _copy_checked(source, target, entry)


def _copy_checked(source, target, entry):
    digest = hashlib.sha256()
    remaining = entry["size"]
    for chunk in iter(lambda: source.read(min(remaining + 1, 1024 * 1024)), b""):
        remaining -= len(chunk)
        if remaining < 0:
            break
        digest.update(chunk)
        target.write(chunk)
    if remaining != 0 or digest.hexdigest() != entry["sha256"]:
        raise CliError(5, "FILE_DIGEST_MISMATCH", f"文件大小或摘要不符：{entry['path']}")


def _validate_public_package(path):
    try:
        with ZipFile(path) as bundle:
            members = bundle.infolist()
            names = {member.filename for member in members}
            if (len(names) != len(members) or len(names) > 256
                    or sum(member.file_size for member in members) > bundle_protocol.ARTIFACT_PACKAGE_MAX_BYTES + 65536):
                raise ValueError
            manifest = json.loads(bundle.read("manifest.json"))
            if not isinstance(manifest, dict) or manifest.get("submission_kind") != "artifact":
                raise ValueError
            entries = manifest_files(manifest)
            if names != {"manifest.json", *(entry["path"] for entry in entries)}:
                raise ValueError
            for entry in entries:
                name = entry["path"]
                if not name.startswith("public/"):
                    raise ValueError
                with bundle.open(name) as source:
                    data = source.read(entry["size"] + 1)
                if len(data) != entry["size"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
                    raise ValueError
    except (BadZipFile, KeyError, TypeError, ValueError, RuntimeError, OSError, OverflowError):
        raise CliError(5, "INVALID_PUBLIC_PACKAGE", "公开产物题包的文件范围或摘要不符") from None


def download_dataset(response, destination, *, dry_run=False):
    manifest = response.get("manifest", response)
    if not isinstance(manifest, dict):
        raise CliError(7, "INVALID_RESPONSE", "服务未返回下载 manifest")
    files = manifest_files(manifest)
    digest = manifest_digest(manifest)
    if response.get("manifest_digest", digest) != digest:
        raise CliError(5, "MANIFEST_DIGEST_MISMATCH", "下载 manifest 与服务端摘要不符")
    package = manifest.get("projection") == "public_package" and manifest.get("submission_kind") == "artifact"
    expected_path = bundle_protocol.ARTIFACT_PACKAGE if package else "evalset.jsonl"
    if [entry["path"] for entry in files] != [expected_path]:
        raise CliError(5, "DATASET_NOT_QUERY_ONLY", "评测集下载只允许包含作答输入文件 evalset.jsonl")
    report = {"path": str(destination), "manifest_digest": digest, "files": len(files), "dry_run": dry_run}
    if "dataset_digest" in manifest:
        report["dataset_digest"] = manifest["dataset_digest"]
    if dry_run:
        return report
    urls = response.get("download_urls")
    if not isinstance(urls, dict) or any(not isinstance(urls.get(entry["path"]), str) for entry in files):
        raise CliError(7, "INVALID_RESPONSE", "下载 manifest 缺少对应文件的下载地址")
    if destination.exists() or destination.is_symlink():
        raise CliError(5, "DESTINATION_EXISTS", "下载目标已存在")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        staged = Path(directory) / "dataset"
        staged.mkdir()
        for entry in files:
            name = entry["path"]
            file = staged / name
            file.parent.mkdir(parents=True, exist_ok=True)
            with open_http(urls[name]) as source, file.open("wb") as target:
                _copy_checked(source, target, entry)
        if package:
            _validate_public_package(staged / expected_path)
        else:
            with (staged / "evalset.jsonl").open("rb") as records:
                for line_number, line in enumerate(records, 1):
                    if not line.strip():
                        continue
                    try:
                        task = json.loads(line)
                    except ValueError:
                        task = None
                    if not isinstance(task, dict) or not task.keys() <= QUERY_FIELDS:
                        raise CliError(5, "DATASET_NOT_QUERY_ONLY", "评测集下载包含非作答输入字段，已拒绝保存",
                                       details={"file": "evalset.jsonl", "line": line_number})
        (staged / "manifest.json").write_bytes(json_bytes(manifest))
        staged.rename(destination)
    return report
