"""Network-free, deterministic assessments bound to frozen rules and Golden."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, DecimalException, localcontext

from .choice import parse_choices
from .identity import digest


RULE_VERSION = "knowledge-objective/1"
RULE_NAMES = frozenset({"exact_match", "alias_match", "set_match", "numeric_match", "schema_match"})
RULE_DIGEST = digest({"version": RULE_VERSION, "rules": sorted(RULE_NAMES), "evidence": "citation-allowlist/1"})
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


def _compare(task, response, expected, rule):
    kind = rule["kind"]
    if task.get("format") in ("single", "multi") and task.get("options"):
        actual = parse_choices(response, task)
        if actual is None or not isinstance(expected, list):
            return _INVALID
        return actual == sorted(expected)
    if kind == "numeric_match":
        try:
            with localcontext() as context:
                context.prec = 80
                units = rule.get("units", {"": 1})
                default = rule.get("default_unit", "")
                actual = _quantity(response, units, default)
                target = _quantity(expected, units, default)
                absolute = _number(rule.get("abs_tol", 0))
                relative = _number(rule.get("rel_tol", 0))
                if min(absolute, relative) < 0:
                    return _INVALID
                return abs(actual - target) <= max(absolute, relative * abs(target))
        except (DecimalException, ValueError, TypeError):
            return _INVALID
    if kind == "set_match":
        actual, target = _set_members(response), _set_members(expected)
        if actual is _INVALID or target is _INVALID:
            return _INVALID
        if "options" in rule:
            options = _set_members(rule["options"])
            if options is _INVALID or not actual <= options:
                return _INVALID
        return actual == target
    if kind == "schema_match":
        return _schema(response, expected, rule)
    actual, target = _normal(response), _normal(expected)
    if actual is _INVALID or target is _INVALID:
        return _INVALID
    return actual == target or (kind == "alias_match" and actual in {_normal(v) for v in rule.get("aliases", [])})


def _schema(response, expected, rule):
    from jsonschema import Draft202012Validator
    from referencing import Registry
    from referencing.exceptions import Unresolvable

    schema = rule.get("schema")
    if not isinstance(schema, dict) or not isinstance(response, dict) or not isinstance(expected, dict):
        return _INVALID
    try:
        if not Draft202012Validator(schema, registry=Registry()).is_valid(response):
            return _INVALID
    except Unresolvable:
        return _INVALID
    checks = [_compare({}, response.get(key), expected.get(key), field)
              for key, field in rule.get("fields", {}).items()]
    if _INVALID in checks:
        return _INVALID
    return all(checks)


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


def verify(task, final_output, golden, rules, *, observed_retrieval=None):
    """Score answer and evidence independently. Only the controller supplies observed retrieval."""
    if not isinstance(final_output, dict):
        final_output = {}
    if rules.get("kind") not in RULE_NAMES:
        raise ValueError("unknown frozen scorer")
    matches = _compare(task, final_output.get("answer"), golden["answer"], rules)
    correct = matches is True
    reason = "INVALID_FORMAT" if matches is _INVALID else "MATCH" if correct else "WRONG_ANSWER"
    return {
        "score": int(correct), "pass": correct, "reason_code": reason,
        "rule_version": RULE_VERSION, **evidence_metrics(final_output, golden, observed_retrieval),
    }
