"""Load a frozen tenant corpus and observe the context delivered by the Worker."""

import hashlib
import json
import os
import re
import time
from pathlib import Path

from src.kb_core.errors import BenchmarkError
from src.kb.local_index import index_chunks, search_chunks


SHA256_PATTERN = r"^[a-f0-9]{64}$"
INDEX_VERSION = "local-bigram/1"
BACKEND = "worker-local"
_CHUNK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:#-]{0,127}")
_CORPUS_LIMIT = 16 * 1024 * 1024
_CHUNK_LIMIT = 10000
_TEXT_LIMIT = 16000
_TOP_K_LIMIT = 20


def load_corpus(tenant, snapshot):
    root = os.environ.get("KB_EVAL_KNOWLEDGE_ROOT")
    if not root or not isinstance(snapshot, str) or not re.fullmatch(SHA256_PATTERN, snapshot):
        raise BenchmarkError(7, "KNOWLEDGE_SNAPSHOT_UNAVAILABLE", "当前租户没有配置该知识库快照")
    namespace = Path(root) / hashlib.sha256(tenant.encode()).hexdigest()
    try:
        filename = (namespace / (snapshot + ".jsonl")).resolve(strict=True)
        if not filename.is_relative_to(Path(root).resolve() / namespace.name) or not filename.is_file():
            raise OSError
        with filename.open("rb") as source:
            raw = source.read(_CORPUS_LIMIT + 1)
    except OSError:
        raise BenchmarkError(7, "KNOWLEDGE_SNAPSHOT_UNAVAILABLE", "当前租户没有可读取的冻结知识库快照") from None
    if len(raw) > _CORPUS_LIMIT or hashlib.sha256(raw).hexdigest() != snapshot:
        raise BenchmarkError(7, "KNOWLEDGE_DIGEST_MISMATCH", "知识库文件超出限制或与冻结摘要不符")
    corpus = {}
    try:
        for line in raw.decode("utf-8").split("\n"):
            if not line.strip():
                continue
            if len(corpus) >= _CHUNK_LIMIT:
                raise ValueError
            chunk = json.loads(line)
            identifier, text = chunk["id"], chunk["text"]
            if (not isinstance(identifier, str) or not _CHUNK_ID.fullmatch(identifier) or identifier in corpus
                    or not isinstance(text, str) or not text.strip() or len(text) > _TEXT_LIMIT):
                raise ValueError
            text.encode("utf-8")
            corpus[identifier] = {"id": identifier, "text": text, "chapter": None}
        if not corpus:
            raise ValueError
    except (ValueError, TypeError, KeyError, RecursionError):
        raise BenchmarkError(7, "INVALID_KNOWLEDGE_SNAPSHOT", "知识库快照中的片段无法解析或存在重复 ID") from None
    return corpus


def retrieval_binding(config, corpus_snapshot, execution_mode):
    knowledge = config["harness"].get("knowledge", [])
    if not isinstance(knowledge, list) or not all(isinstance(item, dict) for item in knowledge):
        raise BenchmarkError(2, "INVALID_KNOWLEDGE_CONFIG", "知识库配置必须是对象列表")
    selected = [item for item in knowledge if isinstance(item.get("retrieval"), dict)
                and item["retrieval"].get("backend") == BACKEND]
    if not selected:
        return None
    if execution_mode != "managed" or config["harness"]["adapter"] not in {"subprocess", "sandbox"}:
        raise BenchmarkError(2, "KNOWLEDGE_RUNNER_NOT_SUPPORTED", "受控检索需要支持知识库输入的受控运行器")
    item = selected[0]
    top_k = item["retrieval"].get("top_k")
    if (len(selected) != 1 or not corpus_snapshot or item.get("snapshot") != corpus_snapshot
            or item.get("index_snapshot") != INDEX_VERSION or type(top_k) is not int or not 1 <= top_k <= _TOP_K_LIMIT
            or set(item["retrieval"]) != {"backend", "top_k"}):
        raise BenchmarkError(2, "INVALID_KNOWLEDGE_CONFIG", "受控检索配置需要当前题库的冻结快照、索引版本和有效 top_k")
    return {"corpus_snapshot": corpus_snapshot, "index_version": INDEX_VERSION, "top_k": top_k}


def managed_retriever(snapshot):
    binding = snapshot.get("retrieval_binding")
    if binding is None:
        return None
    if binding["index_version"] != INDEX_VERSION:
        raise BenchmarkError(7, "INVALID_KNOWLEDGE_SNAPSHOT", "执行环境不支持冻结索引版本")
    chunks = load_corpus(snapshot["tenant"], binding["corpus_snapshot"])
    index = index_chunks(chunks.values())

    def retrieve(question):
        started = time.monotonic()
        started_at_ns = time.time_ns()
        matches = search_chunks(index, question, binding["top_k"])
        context = [{"id": chunk["id"], "text": chunk["text"]} for chunk in matches]
        observation = {"binding": binding, "chunk_ids": [chunk["id"] for chunk in context]}
        span = {"kind": "retrieval", "duration_ms": round((time.monotonic() - started) * 1000), "status": "ok",
                "started_at_ns": started_at_ns, "ended_at_ns": time.time_ns()}
        return context, observation, span

    return retrieve


def observed_retrieval(binding, row, golden):
    observation = row.get("retrieval_observation")
    expected = golden.get("citations")
    if not binding or not expected or not isinstance(observation, dict) or observation.get("binding") != binding:
        return None
    chunk_ids = observation.get("chunk_ids")
    if (not isinstance(chunk_ids, list) or len(chunk_ids) > binding["top_k"]
            or not all(isinstance(identifier, str) and _CHUNK_ID.fullmatch(identifier) for identifier in chunk_ids)):
        return None
    return not set(expected).isdisjoint(chunk_ids)
