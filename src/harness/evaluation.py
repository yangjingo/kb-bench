"""Common session entry point for local and managed Harness execution."""

if __package__.startswith('src.'):
    from src.kb_core.errors import BenchmarkError
else:
    from kb_core.errors import BenchmarkError

from .certified_runner import certified_session
from .pi import pi_session
from .subprocess_runner import subprocess_session


def open_session(plan, *, capture_trace=False, heartbeat=None, gateway_env=None):
    adapter = plan["agent_config"]["harness"]["adapter"]
    if adapter == "pi-local":
        return pi_session(plan, capture_trace=capture_trace, gateway_env=gateway_env)
    if adapter == "subprocess":
        return subprocess_session(plan, capture_trace=capture_trace, gateway_env=gateway_env)
    if adapter == "sandbox" and heartbeat is not None and not capture_trace:
        return certified_session(plan, heartbeat)
    raise BenchmarkError(5, "RUNNER_UNAVAILABLE", "当前模式不支持该 Harness 适配器", details={"adapter": adapter})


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
