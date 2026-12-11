"""Execute an operator-registered public assessment runner with a JSON request."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

if __package__.startswith('src.'):
    from src.kb_core.bundle import SHA256, json_bytes, sha256_file
    from src.kb_core.errors import BenchmarkError
    from src.kb_core.model_observation import finish_model_observation, start_model_observation
    from src.kb_core.tracing import redact_spans
else:
    from kb_core.bundle import SHA256, json_bytes, sha256_file
    from kb_core.errors import BenchmarkError
    from kb_core.model_observation import finish_model_observation, start_model_observation
    from kb_core.tracing import redact_spans



PROTOCOL = "registered-subprocess/1"
_OUTPUT_LIMIT = 512 * 1024
_SYSTEM_ENV = frozenset({"path", "pathext", "systemroot", "windir", "temp", "tmp", "lang", "lc_all"})
_GATEWAY_ENV = frozenset({"VERIFY_LM_BASE_URL", "VERIFY_LM_API_KEY", "VERIFY_LM_AUTH_SCHEME"})


def binding_for(config):
    """Resolve a deployment record without accepting an executable from the caller."""
    name = config["harness"]["name"]
    registry = os.environ.get("KB_REGISTERED_RUNNERS")
    if not registry:
        raise BenchmarkError(5, "RUNNER_NOT_REGISTERED", "当前部署没有注册 subprocess 运行器")
    try:
        with Path(registry).open(encoding="utf-8") as source:
            record = json.load(source)[name]
        if set(record) - {"argv", "files", "revision", "environment", "credential_env"}:
            raise ValueError
        argv, files = record["argv"], record["files"]
        credentials = record.get("credential_env", [])
        if (not isinstance(argv, list) or not argv or any(not isinstance(arg, str) or "\0" in arg for arg in argv)
                or not Path(argv[0]).is_absolute() or Path(argv[0]).suffix.lower() in {".cmd", ".bat", ".ps1"}
                or not isinstance(files, dict) or argv[0] not in files
                or not isinstance(credentials, list) or not set(credentials) <= _GATEWAY_ENV
                or not isinstance(record["environment"], str) or not record["environment"].strip()
                or not isinstance(record["revision"], str) or not record["revision"].strip()):
            raise ValueError
        for path, digest in files.items():
            if not Path(path).is_absolute() or not SHA256.fullmatch(digest):
                raise ValueError
    except (OSError, KeyError, ValueError, TypeError):
        raise BenchmarkError(5, "RUNNER_NOT_REGISTERED", "未找到有效的 subprocess 运行器记录") from None
    if record["revision"] != config["harness"]["revision"]:
        raise BenchmarkError(5, "RUNNER_REVISION_MISMATCH", "注册运行器版本与 AgentConfig 不符")
    record = {**record, "credential_env": sorted(set(credentials))}
    identity = hashlib.sha256(json_bytes(record)).hexdigest()
    return record, {"digest": identity, "environment": record["environment"], "protocol": PROTOCOL}


def _read_reply(stdout, task, repeat, elapsed, *, model_request=None, secrets=(), capture_trace=False):
    stdout.seek(0)
    data = stdout.read(_OUTPUT_LIMIT + 1)
    if len(data) > _OUTPUT_LIMIT:
        raise BenchmarkError(8, "RUNNER_INVALID_OUTPUT", "运行器输出超过大小限制")
    try:
        reply = json.loads(data)
        output = reply["output"]
        if not isinstance(output, dict) or "answer" not in output:
            raise ValueError
        metrics = reply.get("metrics", {})
        if not isinstance(metrics, dict):
            raise ValueError
        for field in ("input_tokens", "output_tokens"):
            if field in metrics and (type(metrics[field]) is not int or metrics[field] < 0):
                raise ValueError
        row = {"task_id": task["id"], "repeat_index": repeat, "execution_attempt": 1, "status": "completed",
               "output": {key: output[key] for key in ("answer", "citations") if key in output},
               "metrics": {key: metrics[key] for key in ("input_tokens", "output_tokens") if key in metrics}}
        if spans := redact_spans(reply.get("spans")):
            row["spans"] = spans
        if capture_trace and "trace_steps" in reply:
            if not isinstance(reply["trace_steps"], list):
                raise ValueError
            row["trace_steps"] = reply["trace_steps"]
        if model_request is not None:
            response = reply.get("model_response")
            response = response if isinstance(response, dict) else {}
            row["model_observation"] = finish_model_observation(
                model_request, response_id=response.get("id"), response_model=response.get("model"), secrets=secrets,
            )
        # Reject non-JSON values accepted by Python's decoder, such as NaN.
        json.dumps(row, allow_nan=False)
    except (ValueError, KeyError, TypeError, RecursionError):
        raise BenchmarkError(8, "RUNNER_INVALID_OUTPUT", "运行器未返回有效的答卷 JSON") from None
    row["metrics"]["latency_ms"] = round(elapsed * 1000)
    return row


def _run_one(argv, env, work, payload, *, timeout, heartbeat, pass_fds=(), model_request=None, capture_trace=False):
    start = time.monotonic()
    deadline = start + timeout
    heartbeat_at = start + 2
    with TemporaryFile(dir=work) as stdin, TemporaryFile(dir=work) as stdout:
        stdin.write(json_bytes(payload))
        stdin.seek(0)
        with subprocess.Popen(argv, cwd=work, env=env, stdin=stdin, stdout=stdout, stderr=subprocess.DEVNULL,
                              pass_fds=pass_fds) as proc:
            try:
                while True:
                    now = time.monotonic()
                    if now >= deadline:
                        raise BenchmarkError(8, "RUNNER_TIMEOUT", "运行器超过当前 Trial 的时间预算")
                    if os.fstat(stdout.fileno()).st_size > _OUTPUT_LIMIT:
                        raise BenchmarkError(8, "RUNNER_INVALID_OUTPUT", "运行器输出超过大小限制")
                    if heartbeat is not None and now >= heartbeat_at:
                        heartbeat()
                        heartbeat_at = now + 2
                    try:
                        status = proc.wait(timeout=min(0.25, deadline - now))
                    except subprocess.TimeoutExpired:
                        continue
                    if status:
                        raise BenchmarkError(8, "RUNNER_EXECUTION_ERROR", "注册运行器未完成作答")
                    break
            finally:
                if proc.poll() is None:
                    proc.kill()
        return _read_reply(stdout, payload["task"], payload["repeat_index"], time.monotonic() - start,
                           model_request=model_request, secrets=(env.get("VERIFY_LM_API_KEY"),),
                           capture_trace=capture_trace)


@contextmanager
def subprocess_session(plan, *, capture_trace=False):
    config = plan["agent_config"]
    record, binding = binding_for(config)
    if plan.get("runner_binding") != binding:
        raise BenchmarkError(5, "RUNNER_CONFIGURATION_CHANGED", "当前运行器与冻结计划的注册摘要不符")
    try:
        for path, digest in record["files"].items():
            if sha256_file(Path(path)) != digest:
                raise BenchmarkError(5, "RUNNER_CONFIGURATION_CHANGED", "运行器文件与注册摘要不符")
    except OSError:
        raise BenchmarkError(5, "RUNNER_CONFIGURATION_CHANGED", "无法读取已注册的运行器文件") from None
    env = {key: value for key, value in os.environ.items()
           if key.lower() in _SYSTEM_ENV or key in record["credential_env"]}
    seeds = plan.get("repeat_seeds", [])
    token_limit = plan.get("budget", {}).get("trial_token_limit")
    with TemporaryDirectory(prefix="kb-bench-runner-") as temporary:
        env.update(HOME=temporary, USERPROFILE=temporary)

        def answer(task, repeat, heartbeat=None, *, knowledge_context=None):
            with TemporaryDirectory(dir=temporary) as work:
                payload = {
                    "agent_config": config, "task": task, "repeat_index": repeat,
                    "seed": seeds[repeat - 1] if seeds else None,
                    "budget": {"timeout_s": plan["timeout_s"], "trial_token_limit": token_limit},
                }
                if knowledge_context is not None:
                    payload["knowledge_context"] = knowledge_context
                attempt = start_model_observation(config["model"]["snapshot"], "subprocess_reported",
                                                  secrets=(env.get("VERIFY_LM_API_KEY"),))
                try:
                    return _run_one(record["argv"], env, work, payload, timeout=plan["timeout_s"],
                                    heartbeat=heartbeat, model_request=attempt, capture_trace=capture_trace)
                except (BenchmarkError, OSError) as error:
                    error.model_observation = finish_model_observation(attempt)
                    raise

        yield answer
