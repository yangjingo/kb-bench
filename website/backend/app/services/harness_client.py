"""Harness 统一出口的网站侧薄客户端。

Harness 的全部实现（注册表 / CLI 子进程执行 / 探测）都在仓库级 src/harness/，
评测（benchmark 矩阵）与网站共用同一出口；本文件只负责：
  1. 把仓库根注入 sys.path（uvicorn 直接启动即可用，不依赖外部环境变量）
  2. 把网站特有的模型网关配置（.env → llm.py）组装成 probe/stream 需要的形状
业务逻辑一律不在本文件实现。
"""

import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.harness import HARNESS_CLI, cli_stream, harness_mode, probe_matrix, provider_config, resolve_harness  # noqa: E402
from . import llm  # noqa: E402

__all__ = ["harness_mode", "resolve_harness", "cli_stream", "probe_all", "HARNESS_CLI", "stream_answer"]


def _model_conns(models_cfg: dict) -> dict:
    """llm.MODELS → src.harness.probe 需要的 conn 形状。"""
    out = {}
    for key, cfg in models_cfg.items():
        if not cfg.get("enabled"):
            continue
        own = cfg.get("conn") or {}
        out[key] = {
            "base": own.get("base") or llm.GATEWAY["base"],
            "key": own.get("key") or llm.GATEWAY["key"],
            "scheme": own.get("scheme") or llm.GATEWAY["scheme"],
            "model_id": cfg.get("model_id", ""),
        }
    return out


def probe_all(force: bool = False) -> dict:
    """全量探测（缓存见 src.harness.probe.TTL）。"""
    _expose_gateway()
    _expose_credentials()
    _ensure_provider_configs()
    return probe_matrix(
        _model_conns(llm.MODELS),
        list(llm.HARNESS_PRESETS),
        harness_cli=HARNESS_CLI,
        force=force,
    )


def stream_answer(model_key: str, harness: str, question: str, evidence: str):
    """统一答案流：CLI 真实调用优先，未装 CLI 降级 API 直连并注入 note 事件。"""
    mode, _path = harness_mode(harness)
    if mode == "cli":
        if harness in {"PI", "OpenCode"} and not _gateway_configured():
            yield {"type": "error", "text": "模型网关缺少配置，请设置 VERIFY_LM_BASE_URL 和 VERIFY_LM_API_KEY"}
            return
        _expose_gateway()
        _expose_credentials()
        pi_agent_dir = _ensure_provider_configs() if harness in {"PI", "OpenCode"} else None
        yield from cli_stream(
            harness, question,
            model_label=llm.MODELS[model_key]["label"],
            model_id=llm.cfg_model_id(model_key),
            pi_agent_dir=pi_agent_dir,
        )
        return
    if harness in HARNESS_CLI:
        yield {"type": "note", "text": f"{harness} CLI 未安装，已降级为 API 直连模式"}
    yield from llm.answer_stream(model_key, harness, question, evidence)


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


def _ensure_provider_configs() -> str | None:
    """为全部 enabled 模型生成 PI/Opencode 的 OpenAI 兼容 provider 配置。"""
    if not _gateway_configured():
        return None
    models = [
        {"id": v["model_id"], "label": v["label"]}
        for v in llm.MODELS.values() if v.get("enabled") and v.get("model_id")
    ]
    provider_config.ensure_opencode_config(models)
    return provider_config.ensure_pi_agent_dir(models, base_url=llm.GATEWAY["base"])
