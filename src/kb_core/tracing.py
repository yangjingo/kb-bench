"""Allowlisted observations from a runner's native trace."""

SPAN_KINDS = {"skill_load": ("Skill load", "CHAIN"), "retrieval": ("Retrieval", "RETRIEVER"),
              "model_request": ("Model request", "LLM"), "tool_call": ("Tool call", "TOOL")}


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
        output.append(detail)
    return output
