"""Allowlisted observations from a runner's native trace."""

SPAN_KINDS = {"skill_load": ("Skill load", "CHAIN"), "retrieval": ("Retrieval", "RETRIEVER"),
              "model_request": ("Model request", "LLM"), "tool_call": ("Tool call", "TOOL")}


def valid_window(start, end):
    """Only use an observed, bounded epoch-nanosecond interval."""
    return (type(start) is int and type(end) is int and
            0 < start <= end < 2**63 and end - start <= 86_400_000_000_000)


def redact_spans(spans):
    if not isinstance(spans, list):
        return []
    output = []
    for span in spans[:64]:
        if not isinstance(span, dict):
            continue
        kind = span.get("kind")
        if not isinstance(kind, str) or kind not in SPAN_KINDS:
            continue
        detail = {"kind": kind}
        elapsed = span.get("duration_ms")
        if type(elapsed) is int and 0 <= elapsed <= 300_000:
            detail["duration_ms"] = elapsed
        if span.get("status") in ("ok", "error"):
            detail["status"] = span["status"]
        start, end = span.get("started_at_ns"), span.get("ended_at_ns")
        if valid_window(start, end):
            detail.update(started_at_ns=start, ended_at_ns=end)
        output.append(detail)
    return output
