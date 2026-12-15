"""Shared wire format and identity for evidence and dataset manifests."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath

SHA256 = re.compile(r"[0-9a-f]{64}\Z")
WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.IGNORECASE)
QUERY_FIELDS = frozenset({"id", "question", "format", "options", "difficulty", "question_type", "output_schema"})
BUNDLE_CONTEXT_FIELDS = ("dataset", "profile", "agent_config_id")
ARTIFACT_PATH = "output/reconciliation.json"
ARTIFACT_MAX_BYTES = 65_536
ARTIFACT_PACKAGE = "task.zip"
ARTIFACT_PACKAGE_MAX_BYTES = 2 * 1024 * 1024
ARTIFACT_VERIFIER = "artifact-json/1"


class ManifestError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def task_prompt(task):
    question = task["question"]
    options = task.get("options")
    if not options:
        return question
    entries = options.items() if isinstance(options, dict) else ((item["label"], item["text"]) for item in options)
    return question + "\n" + "\n".join(f"{label}. {text}" for label, text in entries)


def json_bytes(data, *, sort_keys=False):
    return json.dumps(data, ensure_ascii=False, sort_keys=sort_keys, allow_nan=False, separators=(",", ":")).encode("utf-8")


def answer_content_digest(rows):
    content = []
    for row in rows:
        output = row.get("output")
        answer = output.get("answer") if isinstance(output, dict) else None
        if isinstance(answer, str):
            answer = answer.strip()
        content.append([row["task_id"], row["repeat_index"], row["status"], answer])
    content.sort(key=lambda item: (item[0], item[1]))
    return hashlib.sha256(json_bytes(content, sort_keys=True)).hexdigest()


def manifest_digest(manifest):
    content = {name: value for name, value in manifest.items() if name != "manifest_digest"}
    # Manifest identity uses the fixed JSON manifest schema (strings, integers and arrays).
    digest = hashlib.sha256(json_bytes(content, sort_keys=True)).hexdigest()
    if manifest.get("manifest_digest", digest) != digest:
        raise ManifestError("MANIFEST_DIGEST_MISMATCH", "manifest 摘要校验失败")
    return digest


def manifest_files(manifest):
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise ManifestError("INVALID_MANIFEST", "manifest 必须列出文件")
    paths = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise ManifestError("INVALID_MANIFEST", "文件清单项必须为对象")
        name = entry.get("path")
        size = entry.get("size")
        digest = entry.get("sha256")
        if not isinstance(name, str) or not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ManifestError("INVALID_MANIFEST", "文件清单需要 path、size 与 SHA-256")
        parts = name.split("/")
        if (name.casefold() == "manifest.json" or "\\" in name or ":" in name
                or any(part in {"", ".", ".."} or part.endswith((".", " ")) or WINDOWS_DEVICE.match(part)
                       or any(ord(char) < 32 or char in '<>"|?*' for char in part) for part in parts)
                or type(size) is not int or size < 0 or name.casefold() in paths):
            raise ManifestError("INVALID_MANIFEST", "文件清单包含非法路径、重复项或无效大小")
        paths.add(name.casefold())
    if any(str(parent).casefold() in paths for name in paths for parent in PurePosixPath(name).parents):
        raise ManifestError("INVALID_MANIFEST", "文件清单存在路径层级冲突")
    return files


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
