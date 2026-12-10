"""Freeze operator-provided token pricing and account for all observed attempts."""

import json
import logging
import os
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path


log = logging.getLogger(__name__)
_RATES = ("input_per_million", "output_per_million")
_MILLION = Decimal(1_000_000)


def plan_pricing(model):
    filename = os.environ.get("KB_EVAL_PRICING_FILE")
    if not filename:
        return None
    try:
        prices = json.loads(Path(filename).read_text(encoding="utf-8"))
        record = prices.get(model["provider"], {}).get(model["snapshot"])
        if record is None:
            return None
        if set(record) != {"currency", "version", *_RATES} or not re.fullmatch("[A-Z]{3}", record["currency"]):
            raise ValueError
        if not isinstance(record["version"], str) or not record["version"].strip() or len(record["version"]) > 120:
            raise ValueError
        rates = {key: Decimal(str(record[key])) for key in _RATES}
        if any(not rate.is_finite() or rate < 0 or rate > _MILLION or rate.as_tuple().exponent < -12
               for rate in rates.values()):
            raise ValueError
    except (OSError, AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
        log.warning("Failed to read an evaluation pricing record")
        return None
    return {"currency": record["currency"], "version": record["version"],
            **{key: format(rate, "f") if rate else "0" for key, rate in rates.items()}}


def estimated_cost(pricing, token_limit, trials, attempt_limit):
    if pricing is None:
        return None, "PRICING_UNAVAILABLE"
    if token_limit is None:
        return None, "TOKEN_LIMIT_UNAVAILABLE"
    rate = max(Decimal(pricing[name]) for name in _RATES)
    return float(rate * trials * attempt_limit * token_limit / _MILLION), None


def attempt_costs(pricing, metrics, passed):
    metered = [(row["input_tokens"], row["output_tokens"]) for row in metrics
               if "input_tokens" in row and "output_tokens" in row]
    observed, expected = len(metered), len(metrics)
    result = {"total_cost": None, "currency": None, "cost_per_success": None, "observed_cost": None,
              "pricing_version": None, "source": None, "measurement_scope": None,
              "coverage": {"observed_attempts": observed, "expected_attempts": expected,
                           "rate": observed / expected if expected else None},
              "reason": "PRICING_UNAVAILABLE", "cost_per_success_reason": "PRICING_UNAVAILABLE"}
    if pricing is None:
        return result
    result.update(currency=pricing["currency"], pricing_version=pricing["version"], source="tariff_estimate",
                  measurement_scope="reported_input_output_tokens/1")
    if metered:
        inputs, outputs = (sum(column) for column in zip(*metered))
        input_rate, output_rate = (Decimal(pricing[name]) for name in _RATES)
        observed_cost = (inputs * input_rate + outputs * output_rate) / _MILLION
        result["observed_cost"] = float(observed_cost)
    if not expected or observed < expected:
        result.update(reason="TOKEN_USAGE_INCOMPLETE", cost_per_success_reason="TOKEN_USAGE_INCOMPLETE")
        return result
    result.update(total_cost=float(observed_cost), reason=None,
                  cost_per_success=float(observed_cost / passed) if passed else None,
                  cost_per_success_reason=None if passed else "NO_PASSED_TRIALS")
    return result
