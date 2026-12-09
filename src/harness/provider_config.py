"""Harness CLI 的零 auth 模型网关注入。

各 coding-agent CLI 均支持 OpenAI 兼容自定义 provider；凭据用 ${ENV} / {env:VAR}
插值引用环境变量，不落明文。调用链：
  harness_client（后端）→ expose_gateway_env 注入 VERIFY_LM_* 环境变量
    → ensure_pi_agent_dir / ensure_opencode_config（生成 provider 配置，幂等）
    → cli_runner（cwd=仓库根，PI_CODING_AGENT_DIR 由环境透传）

Claude Code 需要 Anthropic 协议网关（ANTHROPIC_BASE_URL + ANTHROPIC_AUTH_TOKEN），
当前火山网关仅 OpenAI 协议，故 Claude 保持官方登录或外部网关配置。
"""

import json
import os

from .paths import OPENCODE_JSON, PI_AGENT_DIR

GATEWAY_ENV_BASE = "VERIFY_LM_BASE_URL"
GATEWAY_ENV_KEY = "VERIFY_LM_API_KEY"
PROVIDER_NAME = "volc"


def ensure_pi_agent_dir(models: list[dict], base_url: str = "") -> str:
    """生成 PI_CODING_AGENT_DIR/models.json（OpenAI 兼容 provider）。

    models: [{"id": <provider 内短名>, "model_id": <网关 model_id>, "label": ...}]
    """
    os.makedirs(PI_AGENT_DIR, exist_ok=True)
    base = base_url or os.environ.get(GATEWAY_ENV_BASE, "")
    entries = [
        {"id": m["id"], "name": m.get("label", m["id"]), "input": ["text"]}
        for m in models
    ]
    cfg = {
        "$schema": "https://pi.dev/schemas/models.schema.json",
        "providers": {
            PROVIDER_NAME: {
                # PI 仅对 apiKey/headers 做 ${ENV} 插值，baseUrl 直接写值（无敏感性）
                "baseUrl": base,
                "api": "openai-completions",
                "apiKey": f"${{{GATEWAY_ENV_KEY}}}",
                "models": entries,
            }
        },
    }
    path = os.path.join(PI_AGENT_DIR, "models.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return PI_AGENT_DIR


def ensure_opencode_config(models: list[dict]) -> str:
    """生成仓库根 opencode.json（@ai-sdk/openai-compatible provider）。"""
    catalog = {m["id"]: {"name": m.get("label", m["id"])} for m in models}
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "provider": {
            PROVIDER_NAME: {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Volc Gateway",
                "options": {
                    "baseURL": f"{{env:{GATEWAY_ENV_BASE}}}",
                    "apiKey": f"{{env:{GATEWAY_ENV_KEY}}}",
                },
                "models": catalog,
            }
        },
    }
    with open(OPENCODE_JSON, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return OPENCODE_JSON
