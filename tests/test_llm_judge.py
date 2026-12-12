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


def test_gateway_reuses_existing_model_unless_overridden(monkeypatch):
    monkeypatch.delenv("VERIFY_LM_MODEL", raising=False)
    monkeypatch.setenv("KB_MODEL_DSV41", "existing-model")
    assert JudgeConfig.from_env().model == "existing-model"
    monkeypatch.setenv("VERIFY_LM_MODEL", "dedicated-model")
    assert JudgeConfig.from_env().model == "dedicated-model"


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


def test_request_timeout_is_sanitized():
    config = JudgeConfig("https://judge.invalid/v1", "judge-secret", "model")
    stub = fake_dspy("correct")

    def timeout(*args):
        raise TimeoutError(config.api_key)

    stub.Predict = timeout
    with patch.dict(sys.modules, {"dspy": stub}), pytest.raises(JudgeUnavailable, match="request_failed") as failure:
        judge(config, {}, "option B", {}, {})
    assert config.api_key not in str(failure.value) and config.api_key not in repr(config)


def test_judge_redacts_reason_and_handles_empty_answer():
    config = JudgeConfig("https://judge.invalid/v1", "judge-secret", "model")
    with patch.dict(sys.modules, {"dspy": fake_dspy("incorrect", "sensitive judge-secret")}):
        result = judge(config, {}, "answer", {}, {})
        assert result["pass"] is False and config.api_key not in str(result)
        assert judge(config, {}, " ", {}, {})["reason_code"] == "EMPTY_ANSWER"
