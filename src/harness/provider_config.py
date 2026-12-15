"""Harness CLI 的零 auth 模型网关注入。

各 coding-agent CLI 均支持 OpenAI 兼容自定义 provider。Pi 用环境变量名引用凭据，
OpenCode 用 {env:VAR}。调用链：
  harness_client（后端）→ expose_gateway_env 注入 VERIFY_LM_* 环境变量
    → ensure_pi_agent_dir / ensure_opencode_config（生成 provider 配置，幂等）
    → cli_runner（cwd=仓库根，PI_CODING_AGENT_DIR 由环境透传）

Claude Code 需要 Anthropic 协议网关（ANTHROPIC_BASE_URL + ANTHROPIC_AUTH_TOKEN），
当前火山网关仅 OpenAI 协议，故 Claude 保持官方登录或外部网关配置。
"""

import json
import os
from tempfile import NamedTemporaryFile

from .paths import OPENCODE_JSON, PI_AGENT_DIR

GATEWAY_ENV_BASE = "VERIFY_LM_BASE_URL"
GATEWAY_ENV_KEY = "VERIFY_LM_API_KEY"
PROVIDER_NAME = "volc"


def _write_config(path: str, config: dict) -> None:
    payload = json.dumps(config, ensure_ascii=False, indent=2).encode("utf-8")
    try:
        with open(path, "rb") as current:
            if current.read() == payload:
                return
    except FileNotFoundError:
        pass
    with NamedTemporaryFile(dir=os.path.dirname(path), delete=False) as staged:
        staged.write(payload)
        temporary_path = staged.name
    try:
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)


def ensure_pi_agent_dir(models: list[dict], base_url: str = "", *, directory: str | None = None) -> str:
    """生成 PI_CODING_AGENT_DIR/models.json（OpenAI 兼容 provider）。

    models: [{"id": <传给网关的模型 ID>, "label": ...}]
    """
    directory = directory or PI_AGENT_DIR
    os.makedirs(directory, exist_ok=True)
    base = base_url or os.environ.get(GATEWAY_ENV_BASE, "")
    entries = [
        {"id": m["id"], "name": m.get("label", m["id"]), "input": ["text"]}
        for m in models
    ]
    cfg = {
        "$schema": "https://pi.dev/schemas/models.schema.json",
        "providers": {
            PROVIDER_NAME: {
                "baseUrl": base,
                "api": "openai-completions",
                "apiKey": GATEWAY_ENV_KEY,
                "models": entries,
            }
        },
    }
    path = os.path.join(directory, "models.json")
    _write_config(path, cfg)
    return directory


def ensure_opencode_config(models: list[dict], *, directory: str | None = None) -> str:
    """生成 opencode.json，体验场按请求隔离模型配置。"""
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
    path = os.path.join(directory, "opencode.json") if directory else OPENCODE_JSON
    _write_config(path, cfg)
    return path
