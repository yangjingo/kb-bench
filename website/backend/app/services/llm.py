"""Model calls for v1 question sampling, direct answers and arena comparisons.

Playground chat streams through services.harness_client.
"""

import json
import os
import re
import time
import urllib.request

from src.harness.paths import ENV_PATH, load_env_file

load_env_file(ENV_PATH)
_ENV = os.environ  # 统一配置来源：进程环境变量（.env 已在上方注入）

def _gateway(prefix):
    return {"base": _ENV.get(f"{prefix}_BASE_URL", "").rstrip("/"), "key": _ENV.get(f"{prefix}_API_KEY", ""),
            "scheme": _ENV.get(f"{prefix}_AUTH_SCHEME", "Bearer")}


def _model(key, label, default, *, conn=None, enabled=True, **extra):
    return {"label": label, "model_id": _ENV.get(f"KB_MODEL_{key}", default), "enabled": enabled,
            "conn": conn or {}, **extra}


GATEWAY = _gateway("VERIFY_LM")
MODELS = {
    "dsv41": _model("DSV41", "DS41 FLASH", "volcengine/deepseek-v4.1-flash"),
    "glm51": _model("GLM51", "GLM5.3 FLASH", "glm-5.3-flash",
                    note="网关未上架 5.1-flash，取 GLM Flash 系列在售版本 glm-5.3-flash"),
    "qwen4": _model("QWEN4", "Qwen4 MAX", "qwen4-max", note="网关未上架 35B-A3B，取 Qwen4 系列在售版本 qwen4-max"),
    "minimax": _model("MINIMAX", "MiniMax M3.1 Flash", "MiniMax-M3.1-Flash", conn=_gateway("SYNTH_LM")),
    "kimi": _model("KIMI", "Kimi K3.1 Pro", "moonshot/kimi-k3.1-pro"),
    "step": _model("STEP", "Step（网关未上架）", "", enabled=False,
                   note="网关 /models 无 Step 系列；配置 KB_MODEL_STEP + KB_STEP_BASE/KEY 后启用"),
}


def enabled_models() -> list[str]:
    return [k for k, v in MODELS.items() if v.get("enabled")]


def model_connection(model_key: str, gateway=None) -> dict:
    cfg = MODELS.get(model_key, {})
    own = cfg.get("conn") or {}
    if gateway is not None:
        if own.get("base"):
            return {"base": own["base"], "key": own.get("key") or "", "scheme": own.get("scheme") or "Bearer"}
        return {"base": gateway.base_url, "key": gateway.api_key, "scheme": gateway.auth_scheme}
    return {key: own.get(key) or value for key, value in GATEWAY.items()}


def _estimate_tokens(text: str) -> int:
    """中文混合文本粗估：约 1.6 字符 / token。"""
    return max(1, round(len(text) / 1.6))


def _estimate_usage(system: str, question: str, evidence: str, answer_text: str) -> dict:
    return {
        "prompt_tokens": _estimate_tokens(system + question + evidence),
        "completion_tokens": _estimate_tokens(answer_text),
        "total_tokens": 0,
        "estimated": True,
    }


HARNESS_PRESETS: dict[str, str] = {
    "PI": "标准证据问答：严格依据证据作答，明确给出最终值。",
    "OpenCode": "极简模式：直接给出最终值，辅以一句话依据。",
    "DSH": "推理链模式：先列出关键推理步骤，再给出最终值。",
    "Claude Code": "Agentic 编码工作流风格：先规划步骤（todo list）再逐步执行，按需调用计算器，并复述关键结果。",
}


def _messages(harness: str, question: str, evidence: str) -> list[dict]:
    style = HARNESS_PRESETS.get(harness, HARNESS_PRESETS["PI"])
    if evidence.strip():
        system = f"你是智算组网知识助手。只依据给定证据回答，不得编造证据之外的数字。作答风格：{style}"
        user = f"证据：\n{evidence}\n\n问题：{question}\n\n请回答（含最终值）："
    else:
        system = f"你是智算组网知识助手。基于你的知识准确回答；涉及具体参数时如不确定请明确说明。作答风格：{style}"
        user = f"问题：{question}"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def answer(model_key: str, harness: str, question: str, evidence: str, *, gateway=None) -> dict:
    """非流式作答：{text, latency_s, usage, error?}。usage 来自响应 usage 字段，缺失则估算。"""
    cfg = MODELS.get(model_key)
    if not cfg or not cfg.get("enabled"):
        return {"text": "", "latency_s": 0.0, "usage": None, "error": f"模型未接入/未上架：{model_key}"}
    conn = model_connection(model_key, gateway)
    if not conn["base"] or not conn["key"]:
        return {"text": "", "latency_s": 0.0, "usage": None, "error": "模型网关尚未配置"}
    messages = _messages(harness, question, evidence)
    payload = json.dumps({"model": cfg.get("model_id", ""), "temperature": 0, "messages": messages}).encode()
    req = urllib.request.Request(
        f"{conn['base']}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"{conn['scheme']} {conn['key']}"},
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            data = json.loads(r.read().decode())
        text = data["choices"][0]["message"]["content"].strip()
        latency = round(time.perf_counter() - t0, 2)
        usage = data.get("usage")
        if not usage:
            usage = _estimate_usage(messages[0]["content"], question, evidence, text)
        return {"text": text, "latency_s": latency, "usage": usage}
    except Exception as e:
        return {"text": "", "latency_s": round(time.perf_counter() - t0, 2), "usage": None, "error": str(e)[:200]}


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "计算算式并返回结果",
            "parameters": {
                "type": "object",
                "properties": {"expr": {"type": "string", "description": "算式，如 6*16"}},
                "required": ["expr"],
            },
        },
    },
]


def _exec_tool(name: str, arguments: str) -> str:
    try:
        args = json.loads(arguments or "{}")
        if not isinstance(args, dict):
            args = {}
    except json.JSONDecodeError:
        args = {}
    if name == "calculator":
        expr = str(args.get("expr", ""))
        if re.fullmatch(r"[0-9+\-*/().\s]+", expr):
            try:
                return str(eval(expr))  # noqa: S307 字符集已限制为四则运算
            except Exception as e:
                return f"calculator error: {e}"
        return "calculator error: 仅支持四则运算表达式"
    return f"unknown tool: {name}"
