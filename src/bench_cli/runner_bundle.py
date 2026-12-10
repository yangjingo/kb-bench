"""Write a frozen public plan's completed and failed Trials as evidence."""

import sys
import time
from contextvars import ContextVar

try:
    from kb_core.model_observation import redact_model_observation
    from kb_core.trace_protocol import CLIENT_TRACE_PATH, TRACE_SCHEMA, validate_trace
except ModuleNotFoundError:
    from src.kb_core.model_observation import redact_model_observation
    from src.kb_core.trace_protocol import CLIENT_TRACE_PATH, TRACE_SCHEMA, validate_trace

from .artifacts import SHA256, trace_secrets, write_bundle_manifest
from .transport import CliError, json_bytes


show_progress = ContextVar("show_progress", default=True)
trace_redaction_secrets = ContextVar("trace_redaction_secrets", default=None)


def runner_error_status(code):
    return {
        "PI_TIMEOUT": "timeout", "RUNNER_TIMEOUT": "timeout",
        "PI_USED_TOOL": "invalid_output", "RUNNER_INVALID_OUTPUT": "invalid_output",
    }.get(code, "infra_error")


def enforce_token_budget(row, limit):
    if limit is None or row["status"] != "completed":
        return row
    metrics = row.get("metrics", {})
    counts = (metrics.get("input_tokens"), metrics.get("output_tokens"))
    if any(type(value) is not int or value < 0 for value in counts):
        return {**row, "status": "infra_error", "output": {}}
    if sum(counts) > limit:
        return {**row, "status": "budget_exceeded", "output": {}}
    return row


def run_bundle(plan, bundle_dir, session):
    config = plan["agent_config"]
    tasks = plan["tasks"]
    digest = plan["dataset_digest"]
    timeout, repeats = plan["timeout_s"], plan.get("repeat_count", 1)
    if (not SHA256.fullmatch(digest) or len(tasks) * repeats != plan["expected_trials"]
            or type(timeout) is not int or not 1 <= timeout <= 300):
        raise CliError(5, "INVALID_PLAN", "本地运行需要完整的冻结任务与超时设置")
    files = ["config.json", "results.jsonl"]
    trace_path = bundle_dir / CLIENT_TRACE_PATH
    secrets = trace_redaction_secrets.get()
    if secrets is None:
        secrets = trace_secrets()
    limit = plan.get("budget", {}).get("trial_token_limit")
    started = time.monotonic()
    last_step = started
    average = None
    completed = failures = 0
    (bundle_dir / files[0]).write_bytes(json_bytes({"plan_id": plan["plan_id"], "agent_config": config}))
    with session(plan) as answer, (bundle_dir / files[1]).open("wb") as results:
        for task in tasks:
            for repeat in range(1, repeats + 1):
                try:
                    row = enforce_token_budget(answer(task, repeat), limit)
                except CliError as error:
                    row = {"task_id": task["id"], "repeat_index": repeat, "execution_attempt": 1,
                           "status": runner_error_status(error.code), "output": {}}
                    if error.model_observation:
                        row["model_observation"] = error.model_observation
                    if error.trace_steps:
                        row["trace_steps"] = error.trace_steps
                if model_observation := redact_model_observation(row.pop("model_observation", None)):
                    row["model_observation"] = model_observation
                if trace_steps := row.pop("trace_steps", None):
                    record = {"schema_version": TRACE_SCHEMA, "task_id": row["task_id"],
                              "repeat_index": row["repeat_index"], "execution_attempt": row["execution_attempt"],
                              "steps": trace_steps}
                    try:
                        normalized = validate_trace(record, secrets=secrets)
                    except ValueError as error:
                        raise CliError(2, "INVALID_TRACE", "运行器的 Trace 格式无效",
                                       details={"task_id": task["id"], "issue": str(error)}) from None
                    trace_path.parent.mkdir(exist_ok=True)
                    with trace_path.open("ab") as output:
                        output.write(json_bytes(normalized) + b"\n")
                results.write(json_bytes(row) + b"\n")
                results.flush()
                completed += 1
                failures += row["status"] != "completed"
                if show_progress.get():
                    total = plan["expected_trials"]
                    now = time.monotonic()
                    duration = now - last_step
                    last_step = now
                    average = duration if average is None else 0.2 * duration + 0.8 * average
                    eta = round(average * (total - completed))
                    print(f"{config['harness']['name']} {completed}/{total} ({completed / total:.0%}) "
                          f"{task['id']} {row['status']} · 失败 {failures} · ETA {eta}s",
                          file=sys.stderr, flush=True)
    if trace_path.is_file():
        files.append(CLIENT_TRACE_PATH)
    write_bundle_manifest(bundle_dir, plan["plan_id"], digest, files, plan=plan)
