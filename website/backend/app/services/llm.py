"""真实模型调用（含 usage 统计）+ Harness 风格预设 + 流式生成。

模型轴聚焦国内开源模型（经 .env 火山网关，OpenAI 兼容 /chat/completions，Bearer）：
  dsv41   → DS41 FLASH（volcengine/deepseek-v4.1-flash）
  glm51   → GLM5.3 FLASH（glm-5.3-flash，网关 GLM Flash 系列在售版本）
  qwen4   → Qwen4 MAX（qwen4-max，网关 Qwen4 系列在售版本）
  minimax → MiniMax M3.1 Flash（SYNTH_LM 端点/密钥）
  kimi    → Kimi K3.1 Pro（moonshot/kimi-k3.1-pro，补充对比）
  step    → Step（网关未上架，禁用；可经 KB_MODEL_STEP + KB_STEP_BASE/KEY 配置后启用）

可经环境变量 KB_MODEL_<KEY> 覆盖 model_id。
"""

import json
import os
import re
import time
import urllib.request

from src.harness.paths import ENV_PATH, load_env_file

load_env_file(ENV_PATH)
_ENV = os.environ  # 统一配置来源：进程环境变量（.env 已在上方注入）

GATEWAY = {
    "base": _ENV.get("VERIFY_LM_BASE_URL", "").rstrip("/"),
    "key": _ENV.get("VERIFY_LM_API_KEY", ""),
    "scheme": _ENV.get("VERIFY_LM_AUTH_SCHEME", "Bearer"),
}

MODELS: dict[str, dict] = {
    "dsv41": {
        "label": "DS41 FLASH",
        "model_id": _ENV.get("KB_MODEL_DSV41", "volcengine/deepseek-v4.1-flash"),
        "enabled": True,
        "conn": {},  # 默认走 GATEWAY
    },
    "glm51": {
        "label": "GLM5.3 FLASH",
        "model_id": _ENV.get("KB_MODEL_GLM51", "glm-5.3-flash"),
        "enabled": True,
        "conn": {},
        "note": "网关未上架 5.1-flash，取 GLM Flash 系列在售版本 glm-5.3-flash",
    },
    "qwen4": {
        "label": "Qwen4 MAX",
        "model_id": _ENV.get("KB_MODEL_QWEN4", "qwen4-max"),
        "enabled": True,
        "conn": {},
        "note": "网关未上架 35B-A3B，取 Qwen4 系列在售版本 qwen4-max",
    },
    "minimax": {
        "label": "MiniMax M3.1 Flash",
        "model_id": _ENV.get("KB_MODEL_MINIMAX", "MiniMax-M3.1-Flash"),
        "enabled": True,
        "conn": {
            "base": _ENV.get("SYNTH_LM_BASE_URL", "").rstrip("/"),
            "key": _ENV.get("SYNTH_LM_API_KEY", ""),
            "scheme": _ENV.get("SYNTH_LM_AUTH_SCHEME", "Bearer"),
        },
    },
    "kimi": {
        "label": "Kimi K3.1 Pro",
        "model_id": _ENV.get("KB_MODEL_KIMI", "moonshot/kimi-k3.1-pro"),
        "enabled": True,
        "conn": {},
    },
    "step": {
        "label": "Step（网关未上架）",
        "model_id": _ENV.get("KB_MODEL_STEP", ""),
        "enabled": False,
        "conn": {},
        "note": "网关 /models 无 Step 系列；配置 KB_MODEL_STEP + KB_STEP_BASE/KEY 后启用",
    },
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
    return {
        "base": own.get("base") or GATEWAY["base"],
        "key": own.get("key") or GATEWAY["key"],
        "scheme": own.get("scheme") or GATEWAY["scheme"],
    }


def cfg_model_id(model_key: str) -> str:
    return MODELS.get(model_key, {}).get("model_id", "")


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
    "AICO": "表格优先模式：若证据含表格，按行列结构复述关键值。",
    "AIDO": "多跳规划模式：显式列出每一跳的定位与结论，最后给最终值。",
    "AIDA": "保守模式：证据不足以支撑结论时，明确回答证据不足，不得编造。",
    "Claude Code": "Agentic 编码工作流风格：先规划步骤（todo list）再逐步执行，主动调用工具检索/计算，并复述关键结果。",
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_knowledge_base",
            "description": "在智算组网知识库中检索证据片段",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "检索关键词"}},
                "required": ["query"],
            },
        },
    },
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
    payload = json.dumps({"model": cfg_model_id(model_key), "temperature": 0, "messages": messages}).encode()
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
            "name": "search_knowledge_base",
            "description": "在智算组网知识库中检索证据片段",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "检索关键词"}},
                "required": ["query"],
            },
        },
    },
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


def answer_stream(model_key: str, harness: str, question: str, evidence: str, with_tools: bool = True, *, gateway=None):
    """流式作答生成器（多轮工具循环）：yield {type, ...}。

    type: thinking / content / tool_calls（回合结束合并后的完整调用）/
          tool_result（工具执行结果）/ usage / done / error
    工具循环：模型发起 tool_calls → 服务端执行（search=返回证据 / calculator=安全计算）
    → 结果回填 messages → 续流，直至给出最终回答（最多 3 轮）。
    usage 事件携带上下文消耗（网关 usage；缺失按字数估算并标 estimated）。
    """
    cfg = MODELS.get(model_key)
    if not cfg or not cfg.get("enabled"):
        yield {"type": "error", "text": f"模型未接入/未上架：{model_key}"}
        yield {"type": "done"}
        return
    conn = model_connection(model_key, gateway)
    if not conn["base"] or not conn["key"]:
        yield {"type": "error", "text": "模型网关尚未配置"}
        yield {"type": "done"}
        return
    messages = _messages(harness, question, evidence)
    base_payload: dict = {
        "model": cfg_model_id(model_key),
        "temperature": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
        "messages": messages,
    }
    if with_tools:
        base_payload["tools"] = TOOLS

    usage: dict | None = None
    content_acc = ""
    messages_loop = list(messages)

    for _round in range(3):
        payload = dict(base_payload)
        payload["messages"] = messages_loop
        req = urllib.request.Request(
            f"{conn['base']}/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"{conn['scheme']} {conn['key']}"},
        )
        tool_calls: dict[int, dict] = {}
        finish_reason = ""
        round_content = ""
        with urllib.request.urlopen(req, timeout=120) as r:
            for raw in r:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if chunk.get("usage"):
                    usage = chunk["usage"]
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                if choices[0].get("finish_reason"):
                    finish_reason = choices[0]["finish_reason"]
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning:
                    yield {"type": "thinking", "text": reasoning}
                if delta.get("content"):
                    round_content += delta["content"]
                    content_acc += delta["content"]
                    yield {"type": "content", "text": delta["content"]}
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    slot = tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]

        if finish_reason == "tool_calls" and tool_calls:
            calls_list = [tool_calls[i] for i in sorted(tool_calls)]
            yield {
                "type": "tool_calls",
                "tool_calls": [
                    {"function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls_list
                ],
            }
            assistant_msg: dict = {"role": "assistant", "content": round_content or None}
            assistant_msg["tool_calls"] = [
                {"id": c["id"] or f"call_{i}", "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                for i, c in enumerate(calls_list)
            ]
            messages_loop.append(assistant_msg)
            for i, c in enumerate(calls_list):
                result = _exec_tool(c["name"], c["arguments"], evidence)
                yield {"type": "tool_result", "name": c["name"], "result": str(result)[:1200]}
                messages_loop.append({
                    "role": "tool",
                    "tool_call_id": c["id"] or f"call_{i}",
                    "content": str(result)[:4000],
                })
            continue  # 续流下一轮，直至最终回答
        break  # 正常结束（给出回答 / 无工具调用）

    if not usage:
        usage = _estimate_usage(messages[0]["content"], question, evidence, content_acc)
    yield {"type": "usage", "usage": usage}
    yield {"type": "done"}


def _exec_tool(name: str, arguments: str, evidence: str) -> str:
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
    if name == "search_knowledge_base":
        query = str(args.get("query", ""))
        return f"知识库检索结果（query={query}）：\n{evidence[:2000]}"
    return f"unknown tool: {name}"
