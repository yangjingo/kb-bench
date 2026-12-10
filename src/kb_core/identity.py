"""Canonical identity for frozen configuration and evaluation conditions."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from decimal import Decimal


NON_IDENTITY = frozenset({
    "api_key", "api_key_env", "token", "password", "secret", "authorization", "cookie",
    "credential_ref", "credentials_ref", "credential_refs", "display_name", "display_label",
    "label", "comment", "comments", "notes", "trace_destination", "tracing_destination",
})


def canonical_json(value) -> bytes:
    """UTF-8, NFC strings, UTF-16 key order and finite decimal JSON numbers."""
    return _encode(value).encode("utf-8")


def _encode(value) -> str:
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, str):
        return json.dumps(unicodedata.normalize("NFC", value), ensure_ascii=False)
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError("identity cannot contain NaN or Infinity")
        if not number:
            return "0"
        decimal = format(number, "f")
        return decimal.rstrip("0").rstrip(".") if "." in decimal else decimal
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_encode(member) for member in value) + "]"
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError("identity requires JSON values and string object keys")
    normalized = {unicodedata.normalize("NFC", key): member for key, member in value.items()}
    if len(normalized) != len(value):
        raise ValueError("object keys collide after Unicode normalization")
    keys = sorted(normalized, key=lambda key: key.encode("utf-16-be"))
    return "{" + ",".join(_encode(key) + ":" + _encode(normalized[key]) for key in keys) + "}"


def digest(value) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _identity_fields(value):
    if isinstance(value, list):
        return [_identity_fields(member) for member in value]
    if isinstance(value, dict):
        return {
            key: _identity_fields(member) for key, member in value.items()
            if key.casefold().replace("-", "_") not in NON_IDENTITY
        }
    return value


def agent_identity(config: dict) -> str:
    """Preserve Skill/Knowledge order and canonicalize the declared tool set."""
    resolved = _identity_fields(config)
    tools = resolved["harness"].get("tools")
    if isinstance(tools, list):
        members = {canonical_json(tool): tool for tool in tools}
        resolved["harness"]["tools"] = [members[key] for key in sorted(members)]
    return "cfg_" + digest(resolved)


def public_config(config: dict) -> dict:
    """Return the shareable configuration without non-execution metadata."""
    return _identity_fields(config)
