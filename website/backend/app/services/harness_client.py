"""Harness 统一出口的网站侧薄客户端。

Harness 的全部实现（注册表 / CLI 子进程执行 / 探测）都在仓库级 src/harness/，
评测（benchmark 矩阵）与网站共用同一出口；本文件只负责：
  1. 把仓库根注入 sys.path（uvicorn 直接启动即可用，不依赖外部环境变量）
  2. 把网站的模型网关配置组装成 probe/stream 需要的形状
业务逻辑一律不在本文件实现。
"""

import os
import sys
from contextlib import ExitStack
from tempfile import TemporaryDirectory

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.harness import HARNESS_CLI, cli_stream, harness_mode, probe_matrix, provider_config, resolve_harness  # noqa: E402
from src.kb_core.identity import digest  # noqa: E402
from ..verify_lm import gateway_env  # noqa: E402
from . import llm  # noqa: E402

__all__ = ["harness_mode", "resolve_harness", "cli_stream", "probe_all", "HARNESS_CLI", "stream_answer"]


def _model_conns(gateway=None) -> dict:
    """llm.MODELS → src.harness.probe 需要的 conn 形状。"""
    out = {}
    for key, cfg in llm.MODELS.items():
        if not cfg.get("enabled"):
            continue
        out[key] = {
            **llm.model_connection(key, gateway),
            "model_id": cfg.get("model_id", ""),
        }
    return out


def probe_all(force: bool = False, *, gateway=None) -> dict:
    """全量探测（缓存见 src.harness.probe.TTL）。"""
    if gateway is None:
        _expose_gateway()
        _expose_credentials()
        _ensure_provider_configs()
    return probe_matrix(
        _model_conns(gateway),
        list(llm.HARNESS_PRESETS),
        harness_cli=HARNESS_CLI,
        force=force,
        cache_key=digest(gateway_env(gateway)) if gateway else None,
    )


def stream_answer(model_key: str, harness: str, question: str, evidence: str, *, gateway=None):
    """统一答案流：CLI 真实调用优先，未装 CLI 降级 API 直连并注入 note 事件。"""
    mode, _path = harness_mode(harness)
    if mode == "cli":
        _expose_credentials()
        with ExitStack() as stack:
            options = {}
            if harness in {"PI", "OpenCode"}:
                conn = llm.model_connection(model_key, gateway)
                if not conn["base"] or not conn["key"] or conn["key"].startswith("<"):
                    yield {"type": "error", "text": "模型网关缺少配置，请在管理后台设置 Verify LM（VERIFY_LM_API_KEY）"}
                    return
                if gateway is None:
                    _expose_gateway()
                    options["pi_agent_dir"] = _ensure_provider_configs()
                else:
                    options["env_overrides"] = {"VERIFY_LM_BASE_URL": conn["base"], "VERIFY_LM_API_KEY": conn["key"],
                                                "VERIFY_LM_AUTH_SCHEME": conn["scheme"]}
                    models = _enabled_model_configs()
                    if harness == "PI":
                        directory = stack.enter_context(TemporaryDirectory(prefix="kb-playground-pi-"))
                        options["pi_agent_dir"] = provider_config.ensure_pi_agent_dir(models, conn["base"], directory=directory)
                    else:
                        provider_config.ensure_opencode_config(models)
            yield from cli_stream(harness, question, model_label=llm.MODELS[model_key]["label"],
                                  model_id=llm.cfg_model_id(model_key), **options)
        return
    if harness in HARNESS_CLI:
        yield {"type": "note", "text": f"{harness} CLI 未安装，已降级为 API 直连模式"}
    yield from llm.answer_stream(model_key, harness, question, evidence, gateway=gateway)


def _expose_gateway() -> None:
    """把 .env 的火山网关注入进程环境（CLI 配置 ${ENV} 插值用）。"""
    from src.harness.paths import expose_gateway_env

    expose_gateway_env(llm.GATEWAY["base"], llm.GATEWAY["key"])


def _expose_credentials() -> None:
    """把 .env 中的凭据类条目（DEEPSEEK_API_KEY / ANTHROPIC_* 等）注入进程环境。"""
    from src.harness.paths import expose_credential_env

    expose_credential_env(llm._ENV)
    # DSH 桥接火山 KEY：DEEPSEEK_API_KEY 未显式配置时复用火山网关 KEY
    # （配合 DSH_BASE_URL 指向方舟 Anthropic 兼容端点即真实推理）
    os.environ.setdefault("DEEPSEEK_API_KEY", llm.GATEWAY["key"])


def _gateway_configured() -> bool:
    key = llm.GATEWAY["key"]
    return bool(llm.GATEWAY["base"] and key and not key.startswith("<"))


def _enabled_model_configs() -> list[dict]:
    return [
        {"id": v["model_id"], "label": v["label"]}
        for v in llm.MODELS.values() if v.get("enabled") and v.get("model_id")
    ]


def _ensure_provider_configs() -> str | None:
    """为全部 enabled 模型生成 PI/Opencode 的 OpenAI 兼容 provider 配置。"""
    if not _gateway_configured():
        return None
    models = _enabled_model_configs()
    provider_config.ensure_opencode_config(models)
    return provider_config.ensure_pi_agent_dir(models, base_url=llm.GATEWAY["base"])
