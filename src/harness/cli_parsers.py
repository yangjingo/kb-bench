"""CLI JSON 事件流 → 统一 ChatEvent 解析器。

各 harness 的流式模式（均已官方支持）：
  PI          --mode json        ：message_update.assistantMessageEvent deltas（token 级）
  OpenCode    --format json      ：step_start / text / step_finish（事件级，tokens 可提取）
  Claude Code --output-format stream-json --verbose：assistant / user(tool_result) / result
  DSH         --profile headless --json：NDJSON run events（宽容解析）
  text        兜底：纯文本行 → content（非 JSON 模式）

解析器只做行级映射，不发 done（由 cli_runner 在进程正常退出时统一收口）。
"""

import json


def _tool_call_event(name: str, arguments) -> dict:
    if not isinstance(arguments, str):
        try:
            arguments = json.dumps(arguments, ensure_ascii=False)
        except Exception:
            arguments = str(arguments)
    return {"type": "tool_calls", "tool_calls": [{"function": {"name": name, "arguments": arguments or "{}"}}]}


def parse_pi(line: str) -> list[dict]:
    try:
        o = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return []
    if o.get("type") == "message_end":
        message = o.get("message") or {}
        if message.get("role") == "assistant" and message.get("stopReason") == "error":
            return [{"type": "error", "text": str(message.get("errorMessage") or "Pi 请求失败")[:200]}]
    if o.get("type") != "message_update":
        return []
    out: list[dict] = []
    ev = o.get("assistantMessageEvent") or {}
    t = ev.get("type")
    if t == "thinking_delta" and ev.get("delta"):
        out.append({"type": "thinking", "text": ev["delta"]})
    elif t == "text_delta" and ev.get("delta"):
        out.append({"type": "content", "text": ev["delta"]})
    elif t == "toolcall_end":
        tc = ev.get("toolCall") or {}
        name = tc.get("toolName") or tc.get("name") or "tool"
        out.append(_tool_call_event(name, tc.get("arguments") if tc.get("arguments") is not None else tc.get("input")))
    elif t == "error":
        out.append({"type": "error", "text": str(ev.get("error") or ev.get("reason") or "provider error")[:200]})
    u = o.get("usage") or {}
    if u.get("input") is not None:
        out.append({"type": "usage", "usage": {
            "prompt_tokens": u.get("input") or 0,
            "completion_tokens": u.get("output") or 0,
            "total_tokens": u.get("totalTokens") or 0,
        }})
    return out


def parse_opencode(line: str) -> list[dict]:
    try:
        o = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return []
    t = o.get("type")
    part = o.get("part") or {}
    pt = part.get("type") or ""
    out: list[dict] = []
    if t == "text" or pt == "text":
        txt = part.get("text") or o.get("text") or ""
        if txt:
            out.append({"type": "content", "text": txt})
    elif pt.startswith("tool"):
        name = part.get("tool") or part.get("toolName") or "tool"
        out.append(_tool_call_event(name, part.get("input") or part.get("arguments") or part.get("state")))
    elif t == "step_finish" or pt == "step-finish":
        tk = part.get("tokens") or {}
        if tk:
            out.append({"type": "usage", "usage": {
                "prompt_tokens": tk.get("input") or 0,
                "completion_tokens": tk.get("output") or 0,
                "total_tokens": tk.get("total") or 0,
            }})
    elif t == "error":
        err = (o.get("error") or {}).get("data") or {}
        out.append({"type": "error", "text": str(err.get("message") or "opencode error")[:200]})
    return out


def parse_claude(line: str) -> list[dict]:
    try:
        o = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return []
    t = o.get("type")
    out: list[dict] = []
    if t == "assistant":
        for block in (o.get("message") or {}).get("content") or []:
            bt = block.get("type")
            if bt == "text" and block.get("text"):
                out.append({"type": "content", "text": block["text"]})
            elif bt == "tool_use":
                out.append(_tool_call_event(block.get("name") or "tool", block.get("input")))
    elif t == "user":
        for block in (o.get("message") or {}).get("content") or []:
            if block.get("type") == "tool_result":
                content = block.get("content")
                if isinstance(content, list):
                    content = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
                out.append({"type": "tool_result", "name": block.get("tool_use_id") or "tool", "result": str(content or "")[:2000]})
    elif t == "result":
        u = o.get("usage") or {}
        if u:
            out.append({"type": "usage", "usage": {
                "prompt_tokens": u.get("input_tokens") or 0,
                "completion_tokens": u.get("output_tokens") or 0,
                "total_tokens": u.get("total_tokens") or ((u.get("input_tokens") or 0) + (u.get("output_tokens") or 0)),
            }})
        if o.get("subtype") == "error_max_turns" or o.get("is_error"):
            out.append({"type": "error", "text": str(o.get("result") or "claude run error")[:200]})
    return out


def parse_dsh(line: str) -> list[dict]:
    """宽容 NDJSON：识别常见事件形状；无法解析的行按文本输出兜底。"""
    try:
        o = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return [{"type": "content", "text": line + "\n"}] if line.strip() else []
    if not isinstance(o, dict):
        return []
    t = str(o.get("type") or "")
    out: list[dict] = []
    # 真实结构：{"type":"status","phase":"step_end","usage":{"inputTokens":...,"outputTokens":...,"totalTokens":...}}
    if t == "status" and str(o.get("phase") or "").startswith("step_end"):
        u = o.get("usage") or {}
        if u:
            out.append({"type": "usage", "usage": {
                "prompt_tokens": u.get("inputTokens") or 0,
                "completion_tokens": u.get("outputTokens") or 0,
                "total_tokens": u.get("totalTokens") or 0,
            }})
        return out
    if t in ("session", "status", "final"):
        return []  # final.text 与已发 content 重复
    text = o.get("text") or o.get("delta") or o.get("content")
    if isinstance(text, list):
        text = " ".join(str(b.get("text", "")) for b in text if isinstance(b, dict))
    if t in ("error",):
        out.append({"type": "error", "text": str(o.get("message") or o.get("text") or "dsh error")[:200]})
    elif t in ("tool_call", "tool_use", "toolcall") or t.startswith("tool"):
        out.append(_tool_call_event(o.get("name") or o.get("toolName") or "tool", o.get("input") or o.get("arguments")))
    elif isinstance(text, str) and text.strip():
        if "thinking" in t or "reason" in t:
            out.append({"type": "thinking", "text": text})
        else:
            out.append({"type": "content", "text": text})
    elif t in ("done", "finish", "end"):
        pass
    return out


def parse_text(line: str) -> list[dict]:
    return [{"type": "content", "text": line + "\n"}] if line.strip() else []


PARSERS: dict[str, object] = {
    "pi-json": parse_pi,
    "opencode-json": parse_opencode,
    "claude-json": parse_claude,
    "dsh-json": parse_dsh,
    "text": parse_text,
}


def get_parser(name: str):
    return PARSERS.get(name, parse_text)
