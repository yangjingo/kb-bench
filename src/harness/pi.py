"""Run the frozen plan through the installed, non-interactive Pi CLI."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__.startswith('src.'):
    from src.kb_core.bundle import json_bytes
    from src.kb_core.endpoints import checked_url
    from src.kb_core.errors import BenchmarkError
    from src.kb_core.model_observation import finish_model_observation, start_model_observation
else:
    from kb_core.bundle import json_bytes
    from kb_core.endpoints import checked_url
    from kb_core.errors import BenchmarkError
    from kb_core.model_observation import finish_model_observation, start_model_observation

from .choice_prompt import choice_prompt
from .registry import resolve_harness


PI_GATEWAY_PROTOCOL = "openai-completions"


def gateway_endpoint(base):
    url = base.strip().rstrip("/")
    parts = checked_url(url)
    if parts.query:
        raise BenchmarkError(2, "INVALID_URL", "Pi 网关地址需要不含查询参数的 API 根地址")
    return url, parts.hostname


def endpoint_digest(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _command():
    _, binary = resolve_harness("PI")
    if not binary:
        raise BenchmarkError(5, "PI_NOT_FOUND", "没有找到本机 Pi CLI")
    path = Path(binary)
    if path.suffix.lower() not in {".bat", ".cmd"}:
        return [str(path)]
    # Run the npm shim's JavaScript entry directly so the prompt stays one argv item on Windows.
    shim = path.read_text(encoding="utf-8")
    target = re.search(r'"%dp0%\\?((?:node_modules|\.\.)[\\/][^"\r\n]+\.m?js)"', shim, flags=re.I)
    node = shutil.which("node")
    if not target or not node:
        raise BenchmarkError(5, "PI_NOT_FOUND", "无法解析 Pi 的 Windows 启动入口")
    entry = (path.parent / target.group(1)).resolve(strict=True)
    return [node, str(entry)]


def pi_version(command=None):
    try:
        version = subprocess.run([*(command or _command()), "--version"], capture_output=True,
                                 check=True, encoding="utf-8", timeout=25)
    except OSError as error:
        if getattr(error, "winerror", None) == 4551:
            raise BenchmarkError(5, "WINDOWS_EXECUTION_BLOCKED", "Windows 策略拦截了 Pi 或 Node.js") from None
        raise BenchmarkError(5, "PI_VERSION_FAILED", "无法启动 Pi 读取版本") from None
    except (subprocess.SubprocessError, UnicodeError):
        raise BenchmarkError(5, "PI_VERSION_FAILED", "无法读取 Pi 版本") from None
    lines = (version.stdout.strip() or version.stderr.strip()).splitlines()
    if not lines:
        raise BenchmarkError(5, "PI_VERSION_FAILED", "Pi 没有返回版本")
    return lines[0]


def _prompt(task):
    if task["format"] in ("single", "multi"):
        return choice_prompt(task)
    schema = task.get("output_schema")
    schema_hint = f" answer 须满足以下 JSON Schema。{json.dumps(schema, ensure_ascii=False)}" if schema else ""
    return ("独立回答下列问题，不使用工具。只返回 JSON 对象，含 answer 键，其值为答案。"
            "如有适用的来源标记，可在 citations 数组中列出。"
            f"{schema_hint}\n\n{task['question']}")


def _answer(command, task, model, env, work, timeout, repeat=1, *, heartbeat=None, capture_trace=False):
    prompt = _prompt(task)
    argv = [*command, "--mode", "json", "--no-session", "--no-tools", "--no-extensions",
            "--no-context-files", "--model", f"bench/{model}", "-p", prompt]
    secrets = (env["VERIFY_LM_API_KEY"],)
    request = start_model_observation(model, "pi_stream", secrets=secrets)
    start = time.monotonic()
    deadline = start + timeout
    timed_out = False
    with subprocess.Popen(argv, env=env, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          encoding="utf-8", errors="replace") as process:
        while True:
            try:
                stdout, stderr = process.communicate(timeout=max(0.01, min(3, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    process.kill()
                    stdout, stderr = process.communicate()
                    timed_out = True
                    break
                try:
                    if heartbeat is not None:
                        heartbeat()
                except BaseException:
                    process.kill()
                    process.communicate()
                    raise
    message = None
    partial_reply = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") in ("message_end", "message_update"):
            candidate = event.get("message")
            if isinstance(candidate, dict) and candidate.get("role") == "assistant":
                if event["type"] == "message_end":
                    message = candidate
                else:
                    partial_reply = candidate
    response = message or {}
    observation = finish_model_observation(request, response_id=response.get("responseId"),
                                           response_model=response.get("responseModel"), secrets=secrets)
    content = (message or partial_reply or {}).get("content") or []
    visible_text = "".join(part["text"] for part in content if isinstance(part, dict)
                           and part.get("type") == "text" and isinstance(part.get("text"), str))
    used_tool = any(part.get("type") == "toolCall" for part in content if isinstance(part, dict))
    failed = bool(process.returncode or not message or message.get("stopReason") in {"error", "aborted"})
    trace_steps = None
    if capture_trace:
        trace_steps = [{
            "kind": "model_request", "status": "error" if failed or used_tool else "ok",
            "started_at": observation["started_at"], "ended_at": observation["ended_at"],
            "inputs": {"messages": [{"role": "user", "content": prompt}]},
            "outputs": {"messages": [{"role": "assistant", "content": visible_text}]} if visible_text else None,
        }]
    if timed_out:
        raise BenchmarkError(8, "PI_TIMEOUT", "Pi 作答超时", retryable=True,
                       model_observation=observation, trace_steps=trace_steps)
    if failed:
        failure = (message or {}).get("errorMessage") or stderr.strip() or "无可用的助手消息"
        raise BenchmarkError(8, "PI_FAILED", f"Pi 作答失败：{task['id']}",
                       details={"reason": failure.replace(env["VERIFY_LM_API_KEY"], "[redacted]")[:240]},
                       model_observation=observation, trace_steps=trace_steps)
    if used_tool:
        raise BenchmarkError(8, "PI_USED_TOOL", f"Pi 在闭卷评测中调用了工具：{task['id']}",
                       model_observation=observation, trace_steps=trace_steps)
    text = visible_text.strip().replace(env["VERIFY_LM_API_KEY"], "[redacted]")
    output = {"answer": text}
    if task["format"] not in ("single", "multi"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and "answer" in parsed:
                output = {key: parsed[key] for key in ("answer", "citations") if key in parsed}
        except (ValueError, RecursionError):
            pass
    metrics = {"latency_ms": round((time.monotonic() - start) * 1000)}
    usage = message.get("usage")
    if isinstance(usage, dict):
        for field, metric in (("input", "input_tokens"), ("output", "output_tokens")):
            if type(usage.get(field)) is int and usage[field] >= 0:
                metrics[metric] = usage[field]
    return {
        "task_id": task["id"], "repeat_index": repeat, "execution_attempt": 1, "status": "completed",
        "output": output, "metrics": metrics, "model_observation": observation,
        "spans": [{"kind": "model_request", "status": "ok"}],
        **({"trace_steps": trace_steps} if trace_steps else {}),
    }


@contextmanager
def pi_session(plan, *, capture_trace=False):
    config = plan["agent_config"]
    model = config["model"]["snapshot"]
    timeout = plan["timeout_s"]
    base = os.environ.get("VERIFY_LM_BASE_URL", "").strip()
    key = os.environ.get("VERIFY_LM_API_KEY", "")
    if not base or not key or key.startswith("<"):
        raise BenchmarkError(3, "MODEL_GATEWAY_REQUIRED", "请设置 VERIFY_LM_BASE_URL 和 VERIFY_LM_API_KEY")
    base, _ = gateway_endpoint(base)
    expected_gateway = config["harness"].get("pi_gateway_digest")
    if expected_gateway is not None and expected_gateway != endpoint_digest(base):
        raise BenchmarkError(5, "MODEL_GATEWAY_MISMATCH", "运行环境的网关与 AgentConfig 中确认的地址不一致")
    command = _command()
    if pi_version(command) != config["harness"]["revision"]:
        raise BenchmarkError(5, "PI_REVISION_MISMATCH", "本地 Pi 版本与 AgentConfig 的 revision 不符，请重新运行 init-agent")
    with TemporaryDirectory(prefix="kb-bench-pi-") as directory:
        work = Path(directory)
        agent = work / "agent"
        agent.mkdir()
        (agent / "models.json").write_bytes(json_bytes({"providers": {"bench": {
            "baseUrl": base, "api": PI_GATEWAY_PROTOCOL, "apiKey": "VERIFY_LM_API_KEY",
            "models": [{"id": model, "name": model, "input": ["text"]}],
        }}}))
        allowed = {"path", "pathext", "systemroot", "windir", "comspec", "temp", "tmp", "lang", "lc_all",
                   "https_proxy", "http_proxy", "no_proxy", "node_extra_ca_certs", "ssl_cert_file"}
        env = {name: value for name, value in os.environ.items() if name.lower() in allowed}
        env.update(PI_CODING_AGENT_DIR=str(agent), HOME=str(work), USERPROFILE=str(work), VERIFY_LM_API_KEY=key)
        yield lambda task, repeat, heartbeat=None: _answer(command, task, model, env, work, timeout, repeat,
                                                            heartbeat=heartbeat, capture_trace=capture_trace)
