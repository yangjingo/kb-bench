"""Portable evidence for steps observed during one trial attempt."""

import json
from datetime import datetime, timedelta, timezone

from .tracing import SPAN_KINDS


CLIENT_TRACE_PATH = "traces/client.jsonl"
TRACE_SCHEMA = "kb-client-trace/1"
_RECORD_KEYS = {"schema_version", "task_id", "repeat_index", "execution_attempt", "steps"}
_STEP_KEYS = {"kind", "status", "started_at", "ended_at", "inputs", "outputs"}
_PRIVATE_KEYS = {"apikey", "xapikey", "authorization", "password", "secret", "token", "accesstoken", "refreshtoken",
                 "credential", "credentials", "cookie", "setcookie", "privatekey", "thinking", "reasoning",
                 "chainofthought", "xapitoken"}
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSECOND = timedelta(microseconds=1)


def trace_timestamp_ns(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("step timestamps must be timezone-aware ISO 8601 strings")
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("step timestamps must be timezone-aware ISO 8601 strings") from None
    if timestamp.tzinfo is None:
        raise ValueError("step timestamps must specify a timezone")
    return ((timestamp - _EPOCH) // _MICROSECOND) * 1000


def trace_attempt(row):
    return row["task_id"], row["repeat_index"], row.get("execution_attempt", 1)


def trace_payload(value, secrets, depth=0):
    if depth > 16:
        raise ValueError("step payload is too deeply nested")
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            clean = trace_payload(key, secrets, depth + 1)
            private = "".join(char for char in key.casefold() if char.isalnum()) in _PRIVATE_KEYS
            if private:
                if secrets is None:
                    raise ValueError("step payload includes a private field")
                continue
            if clean in result:
                raise ValueError("step payload contains duplicate keys after redaction")
            result[clean] = trace_payload(item, secrets, depth + 1)
        return result
    if isinstance(value, list):
        return [trace_payload(item, secrets, depth + 1) for item in value]
    if isinstance(value, str) and secrets is not None:
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[redacted]")
    return value


def validate_trace(record, *, secrets=None):
    if not isinstance(record, dict) or set(record) != _RECORD_KEYS or record["schema_version"] != TRACE_SCHEMA:
        raise ValueError("expected a kb-client-trace/1 record")
    task, repeat, attempt = trace_attempt(record)
    if (not isinstance(task, str) or not task.strip() or type(repeat) is not int or repeat < 1
            or type(attempt) is not int or attempt < 1):
        raise ValueError("invalid trace attempt identity")
    steps = record["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= 64:
        raise ValueError("a trace must contain 1–64 observed steps")
    normalized = []
    previous_start = None
    for step in steps:
        if (not isinstance(step, dict) or set(step) != _STEP_KEYS
                or step["kind"] not in SPAN_KINDS or step["status"] not in ("ok", "error")):
            raise ValueError("invalid trace step fields")
        start = trace_timestamp_ns(step["started_at"])
        end = trace_timestamp_ns(step["ended_at"])
        if end < start or end - start > 3_600_000_000_000 or (previous_start is not None and start < previous_start):
            raise ValueError("invalid trace step time or order")
        previous_start = start
        cleaned = {field: trace_payload(step[field], secrets) for field in ("inputs", "outputs")}
        if len(json.dumps(cleaned, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 128 * 1024:
            raise ValueError("step input and output exceed 128 KiB")
        normalized.append({**step, **cleaned})
    return {**record, "steps": normalized}


def trace_records(lines, attempts, *, secrets=None):
    records = {}
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = validate_trace(json.loads(line), secrets=secrets)
            key = trace_attempt(record)
            if key not in attempts or key in records:
                raise ValueError("unknown or duplicate trace attempt")
        except (ValueError, TypeError, OverflowError, RecursionError) as error:
            reason = "invalid trace record" if isinstance(error, (TypeError, OverflowError, RecursionError)) else str(error)
            raise ValueError(f"line {number}: {reason}") from None
        records[key] = record
    if not records:
        raise ValueError("trace file contains no records")
    return records


def trace_template():
    return {
        "schema_version": TRACE_SCHEMA, "task_id": "TASK_ID", "repeat_index": 1, "execution_attempt": 1,
        "steps": [{
            "kind": "model_request", "status": "ok",
            "started_at": "2000-01-01T00:00:00Z", "ended_at": "2000-01-01T00:00:01Z",
            "inputs": {"messages": [{"role": "user", "content": "OBSERVED_PROMPT"}]},
            "outputs": {"messages": [{"role": "assistant", "content": "OBSERVED_REPLY"}]},
        }],
    }
