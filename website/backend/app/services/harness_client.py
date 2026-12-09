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
    _expose_gateway()
    _ensure_provider_configs()
    mode, _path = harness_mode(harness)
    if mode == "cli":
        yield from cli_stream(
            harness, question,
            model_label=llm.MODELS[model_key]["label"],
            model_id=_short_model_id(model_key),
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


def _short_model_id(model_key: str) -> str:
    """网关 model_id 可能含组织前缀（volcengine/deepseek-v4.1-flash）→ 取末段作短名。"""
    model_id = llm.cfg_model_id(model_key)
    return model_id.rsplit("/", 1)[-1] or model_key


def _ensure_provider_configs() -> None:
    """为全部 enabled 模型生成 PI/Opencode 的 OpenAI 兼容 provider 配置。"""
    from src.harness import provider_config as pc

    models = [
        {"id": _short_model_id(k), "model_id": llm.cfg_model_id(k), "label": v["label"]}
        for k, v in llm.MODELS.items() if v.get("enabled")
    ]
    pc.ensure_pi_agent_dir(models, base_url=llm.GATEWAY["base"])
    pc.ensure_opencode_config(models)
