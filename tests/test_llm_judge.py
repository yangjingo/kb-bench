import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kb_core.llm_judge import JudgeConfig, JudgeUnavailable, judge


def fake_dspy(verdict, reason="fixture"):
    return SimpleNamespace(
        Signature=lambda *args: args,
        LM=lambda *args, **kwargs: object(),
        Predict=lambda signature: lambda **values: SimpleNamespace(verdict=verdict, reason=reason),
        context=lambda **kwargs: nullcontext(),
    )


def test_judge_accepts_dspy_verdict():
    config = JudgeConfig("https://judge.invalid/v1", "test-secret", "judge-model")
    with patch.dict(sys.modules, {"dspy": fake_dspy("correct")}):
        result = judge(config, {"question": "Q"}, {"answer": "A with explanation"},
                       {"answer": "A"}, {"kind": "exact_match"})
    assert result["pass"] and result["judge_model"] == "judge-model"
    assert "test-secret" not in str(result)


@pytest.mark.parametrize("verdict", ["uncertain", "maybe", ""])
def test_unusable_dspy_verdict_never_becomes_wrong_answer(verdict):
    config = JudgeConfig("https://judge.invalid/v1", "test-secret", "judge-model")
    with patch.dict(sys.modules, {"dspy": fake_dspy(verdict)}), pytest.raises(JudgeUnavailable):
        judge(config, {}, {}, {}, {})
