"""Private provenance for a model invocation observed by an evaluation adapter."""

import re
from datetime import datetime, timezone
from uuid import uuid4


_SOURCES = frozenset({"pi_stream", "subprocess_reported"})
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,179}")
_INVOCATION_ID = re.compile(r"[a-f0-9]{32}")


def _identifier(value, secrets=()):
    if (isinstance(value, str) and _ID.fullmatch(value) and "//" not in value
            and not any(secret and secret in value for secret in secrets)):
        return value
    return None


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return stamp.astimezone(timezone.utc).isoformat() if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def start_model_observation(model, source, *, secrets=()):
    return {"invocation_id": uuid4().hex, "requested_model": _identifier(model, secrets),
            "source": source, "started_at": datetime.now(timezone.utc).isoformat()}


def finish_model_observation(request, *, response_id=None, response_model=None, secrets=()):
    return {
        **request, "ended_at": datetime.now(timezone.utc).isoformat(),
        "response_id": _identifier(response_id, secrets), "response_model": _identifier(response_model, secrets),
    }


def redact_model_observation(value):
    if not isinstance(value, dict):
        return None
    source, invocation = value.get("source"), value.get("invocation_id")
    if not isinstance(source, str) or source not in _SOURCES:
        return None
    if not isinstance(invocation, str) or not _INVOCATION_ID.fullmatch(invocation):
        return None
    started_at, ended_at = _timestamp(value.get("started_at")), _timestamp(value.get("ended_at"))
    if not started_at or not ended_at:
        return None
    return {"invocation_id": invocation, "source": source, "started_at": started_at, "ended_at": ended_at,
            **{field: _identifier(value.get(field)) for field in ("requested_model", "response_id", "response_model")}}
