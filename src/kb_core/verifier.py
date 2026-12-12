"""Reference validation for dataset publication and independent evidence metrics."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, DecimalException, localcontext

RULE_NAMES = frozenset({"exact_match", "alias_match", "set_match", "numeric_match", "schema_match"})
_NUMBER = re.compile(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(\S.*?)?\s*\Z")
_INVALID = object()


def _normal(value):
    if isinstance(value, str):
        return ("text", " ".join(unicodedata.normalize("NFKC", value).casefold().split()))
    if type(value) is bool:
        return ("boolean", value)
    if type(value) is int:
        return ("integer", value)
    return _INVALID


def _number(value):
    if type(value) not in (str, int, float, Decimal):
        raise ValueError("expected a decimal number")
    result = Decimal(str(value))
    if not result.is_finite() or (result and abs(result.adjusted()) > 300):
        raise ValueError("non-finite or out-of-range decimal")
    return result


def _quantity(data, units, default_unit):
    if isinstance(data, dict):
        value, unit = data.get("value"), data.get("unit", default_unit)
    elif isinstance(data, str):
        found = _NUMBER.fullmatch(unicodedata.normalize("NFKC", data))
        if not found:
            raise ValueError("invalid quantity")
        value, unit = found.group(1), found.group(2) or default_unit
    else:
        value, unit = data, default_unit
    if not isinstance(unit, str) or unit not in units:
        raise ValueError("unrecognized unit")
    factor = _number(units[unit])
    if factor <= 0:
        raise ValueError("unit scale must be positive")
    return _number(value) * factor


def _set_members(items):
    if not isinstance(items, list) or not items:
        return _INVALID
    members = [_normal(item) for item in items]
    unique = set(members)
    if _INVALID in unique or len(unique) != len(members):
        return _INVALID
    return unique


def validate_reference(expected, rule):
    """Reject malformed references at publication time, without grading any candidate."""
    kind = rule["kind"]
    if kind not in RULE_NAMES:
        raise ValueError("unknown reference rule")
    if kind == "numeric_match":
        try:
            with localcontext() as context:
                context.prec = 80
                _quantity(expected, rule.get("units", {"": 1}), rule.get("default_unit", ""))
                if min(_number(rule.get("abs_tol", 0)), _number(rule.get("rel_tol", 0))) < 0:
                    raise ValueError("negative tolerance")
        except DecimalException as exc:
            raise ValueError("invalid quantity") from exc
    elif kind == "set_match":
        members = _set_members(expected)
        options = _set_members(rule["options"]) if "options" in rule else members
        if members is _INVALID or options is _INVALID or not members <= options:
            raise ValueError("invalid reference set")
    elif kind == "schema_match":
        from jsonschema import Draft202012Validator
        from referencing import Registry
        from referencing.exceptions import Unresolvable

        schema = rule.get("schema")
        if not isinstance(schema, dict) or not isinstance(expected, dict):
            raise ValueError("invalid structured reference")
        try:
            if not Draft202012Validator(schema, registry=Registry()).is_valid(expected):
                raise ValueError("reference does not match schema")
        except Unresolvable as exc:
            raise ValueError("unresolved reference") from exc
        for key, field in rule.get("fields", {}).items():
            validate_reference(expected[key], field)
    elif _normal(expected) is _INVALID:
        raise ValueError("invalid reference")


def _citations(output, golden):
    citations = output.get("citations")
    if citations is None or citations == []:
        return "missing" if golden.get("citations") else "unobserved", None
    if not isinstance(citations, list) or not all(isinstance(citation, str) and citation for citation in citations):
        return "invalid", False
    known = set(golden.get("source_citations", golden.get("citations", ())))
    if not set(citations) <= known:
        return "invalid", False
    hit = bool(set(citations) & set(golden.get("citations", ())))
    return ("matched" if hit else "out_of_scope"), hit


def evidence_metrics(output, golden, observed_retrieval):
    evidence, citation_hit = _citations(output, golden)
    return {"evidence_status": evidence, "citation_hit": citation_hit,
            "retrieval_hit": observed_retrieval if isinstance(observed_retrieval, bool) else None}
