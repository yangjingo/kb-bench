"""Load the same active Verify LM configuration in the API and Workers."""

import json
import logging
from time import monotonic
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from sqlalchemy.orm import Session

from src.kb_core.llm_judge import JudgeConfig, JudgeUnavailable, judge

from .models import VerifyLMSettings

log = logging.getLogger("uvicorn.error.verify_lm")


class _NoModelRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def list_gateway_models(base_url: str, api_key: str, auth_scheme: str) -> list[str]:
    request = Request(f"{base_url}/models", headers={"Accept": "application/json",
                                                      "Authorization": f"{auth_scheme} {api_key}"})
    limit = 4 * 1024 * 1024
    with build_opener(ProxyHandler({}), _NoModelRedirect()).open(request, timeout=8) as response:
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("Model catalog exceeds response size limit")
    catalog = json.loads(payload)
    items = catalog.get("data") if isinstance(catalog, dict) else None
    if not isinstance(items, list):
        raise ValueError("Expected a model catalog with a data list")
    models = set()
    for item in items:
        identifier = item.get("id") if isinstance(item, dict) else None
        if (isinstance(identifier, str) and 0 < len(identifier) <= 256 and identifier == identifier.strip()
                and api_key not in identifier):
            models.add(identifier)
    return sorted(models)


def stored_config(settings: VerifyLMSettings | None) -> JudgeConfig:
    if settings is None:
        return JudgeConfig.from_env()
    return JudgeConfig(settings.base_url, settings.api_key, settings.model, settings.auth_scheme)


def active_config(db: Session) -> JudgeConfig:
    return stored_config(db.get(VerifyLMSettings, 1))


def online_config(db: Session) -> JudgeConfig | None:
    settings = db.get(VerifyLMSettings, 1)
    return stored_config(settings) if settings else None


def gateway_env(config: JudgeConfig) -> dict[str, str]:
    return {"VERIFY_LM_BASE_URL": config.base_url, "VERIFY_LM_API_KEY": config.api_key,
            "VERIFY_LM_AUTH_SCHEME": config.auth_scheme}


def check_judge(config: JudgeConfig) -> None:
    task = {"question": "2 + 2 等于几？", "format": "single", "options": {"A": "4", "B": "5"}}
    samples = [("我的答案是 A，结果是 4。", True), ("我的答案是 B，结果是 5。", False)]
    for number, (answer, expected) in enumerate(samples, start=1):
        started = monotonic()
        log.info("Verify LM check sample %d/%d started", number, len(samples))
        try:
            result = judge(config, task, answer, {"answer": ["A"]}, {"kind": "exact_match"})
            if result["pass"] is not expected:
                raise JudgeUnavailable("unexpected_verdict")
        except JudgeUnavailable as error:
            log.warning("Verify LM check sample %d/%d failed after %.1fs (%s)",
                        number, len(samples), monotonic() - started, error)
            raise
        log.info("Verify LM check sample %d/%d passed in %.1fs", number, len(samples), monotonic() - started)
