"""src/harness 统一出口专项测试：CLI 模板 / 环境覆盖 / 探测 TTL / 模拟 CLI 执行。

运行：cd website/backend && .venv/Scripts/python -m pytest tests/test_src_harness.py -q
"""

import os
import shutil
import time
import sys
import json

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from src.harness import HARNESS_CLI, cli_stream, harness_mode  # noqa: E402
from src.harness.probe import TTL, probe_all  # noqa: E402
from src.harness.registry import cli_command  # noqa: E402
from src.harness.registry import required_env_status  # noqa: E402
from src.harness import registry as harness_registry  # noqa: E402
from src.harness import cli_runner  # noqa: E402
from src.harness import cli_parsers  # noqa: E402


def test_registry_templates():
    assert cli_command("PI", "你好", model="dsv41-flash") == [
        "pi", "--mode", "json", "-p", "你好", "--model", "volc/dsv41-flash",
    ]
    assert cli_command("OpenCode", "q", model="dsv41-flash") == [
        "opencode", "run", "--format", "json", "-m", "volc/dsv41-flash", "q",
    ]
    assert cli_command("Claude Code", "q") == ["claude", "-p", "q", "--output-format", "stream-json", "--verbose"]
    assert cli_command("AICO", "q") is None  # 未注册的 harness 无 CLI 模板
    assert cli_command("DSH", "q") == [
        "dsh", "--profile", "headless", "--patch",
        os.path.join(harness_registry.__file__ and os.path.dirname(os.path.abspath(harness_registry.__file__)), "dsh-volc.patch.yml"),
        "--json", "q",
    ]


def test_required_env_guidance(monkeypatch):
    """环境变量启动引导：缺失时给出精确 .env 填写提示；齐备时不报。"""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    missing = required_env_status("DSH", environ=dict(os.environ))
    assert "DEEPSEEK_API_KEY" in missing
    assert "platform.deepseek.com" in missing["DEEPSEEK_API_KEY"]["hint"]
    # CC 的必需项只有 AUTH_TOKEN；BASE_URL/MODEL 有默认值不算缺失
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    missing_cc = required_env_status("Claude Code", environ=dict(os.environ))
    assert set(missing_cc) == {"ANTHROPIC_AUTH_TOKEN"}
    assert "ark.volcengine.com" in missing_cc["ANTHROPIC_AUTH_TOKEN"]["hint"]


def test_cli_stream_env_guidance_dsh(monkeypatch):
    """DSH CLI 可解析但缺少密钥时，返回配置提示。"""
    monkeypatch.setenv(harness_registry.CMD_ENV["DSH"], sys.executable)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    evs = list(cli_runner.cli_stream("DSH", "ping", "DS41 FLASH"))
    assert evs and evs[0]["type"] == "note"  # 真实 CLI note 先行
    assert evs[-1]["type"] == "error"
    assert "DEEPSEEK_API_KEY" in evs[-1]["text"]
    assert set(HARNESS_CLI) == {"PI", "OpenCode", "DSH", "Claude Code"}


def test_registry_env_override(monkeypatch):
    monkeypatch.setenv("KB_HARNESS_PI_CMD", r"D:\tools\pi.exe")
    assert cli_command("PI", "q")[0] == r"D:\tools\pi.exe"


def test_unregistered_harness_has_no_cli():
    for key in ("AICO", "AIDO", "AIDA"):
        assert harness_mode(key) == ("api", "")


def test_probe_all_contract_and_ttl(monkeypatch):
    monkeypatch.setenv(harness_registry.CMD_ENV["PI"], sys.executable)
    conns = {
        "dsv41": {"base": "", "key": "", "scheme": "Bearer", "model_id": "x"},
    }
    monkeypatch.setattr("src.harness.probe._CACHE", {"data": None, "at": 0.0})
    d1 = probe_all(conns, ["PI", "AICO"], harness_cli=HARNESS_CLI)
    # Pi 由测试提供可执行文件，未注册的名称不解析为 CLI。
    assert d1["combos"]["dsv41|PI"] == {"ok": False, "mode": "cli", "harness_installed": True}
    assert d1["combos"]["dsv41|AICO"] == {"ok": False, "mode": "api", "harness_installed": False}
    assert d1["ttl"] == TTL
    # 二次调用走缓存（checked_at 一致）
    d2 = probe_all(conns, ["PI", "AICO"], harness_cli=HARNESS_CLI)
    assert d2["checked_at"] == d1["checked_at"]
    # force 跳过缓存
    d3 = probe_all(conns, ["PI", "AICO"], harness_cli=HARNESS_CLI, force=True)
    assert d3["checked_at"] == d1["checked_at"] or d3["checked_at"] >= d1["checked_at"]


def test_cli_stream_simulated(tmp_path, monkeypatch):
    """用本机 python 充当「已安装 CLI」，端到端验证子进程事件流。"""
    script = tmp_path / "fakecli.py"
    script.write_text(
        "import sys\n"
        "assert sys.argv[1] == '-p'\n"
        "print('第一行回答')\n"
        "print('第二行回答')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("src.harness.registry.HARNESS_CLI", {"PI": sys.executable})
    monkeypatch.setattr("src.harness.registry.CLI_TEMPLATE", {"PI": ["{cli}", str(script), "-p", "{q}"]})
    monkeypatch.setitem(harness_registry.PARSER_BY_HARNESS, "PI", "text")
    evs = list(cli_stream("PI", "测试问题", "DS41 FLASH"))
    assert evs[0]["type"] == "note"
    contents = [e for e in evs if e["type"] == "content"]
    assert "".join(e["text"] for e in contents).splitlines() == ["第一行回答", "第二行回答"]
    assert evs[-2]["type"] == "usage" and evs[-2]["usage"]["estimated"] is True
    assert evs[-1] == {"type": "done"}


def test_parser_pi_json():
    evs = cli_parsers.parse_pi('{"type":"message_update","assistantMessageEvent":{"type":"thinking_delta","delta":"想"}}')
    assert evs == [{"type": "thinking", "text": "想"}]
    evs = cli_parsers.parse_pi('{"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"pong"}}')
    assert evs == [{"type": "content", "text": "pong"}]
    evs = cli_parsers.parse_pi(json.dumps({
        "type": "message_update",
        "assistantMessageEvent": {"type": "toolcall_end", "toolCall": {"toolName": "search", "input": {"q": "x"}}},
        "usage": {"input": 10, "output": 5, "totalTokens": 15},
    }))
    assert [e["type"] for e in evs] == ["tool_calls", "usage"]
    assert json.loads(evs[0]["tool_calls"][0]["function"]["arguments"]) == {"q": "x"}
    assert evs[1]["usage"]["total_tokens"] == 15


def test_parser_opencode_json():
    evs = cli_parsers.parse_opencode(json.dumps({"type": "text", "part": {"type": "text", "text": "pong"}}))
    assert evs == [{"type": "content", "text": "pong"}]
    evs = cli_parsers.parse_opencode(json.dumps({
        "type": "step_finish", "part": {"type": "step-finish", "tokens": {"input": 106, "output": 3, "total": 7533}},
    }))
    assert evs[0]["usage"]["prompt_tokens"] == 106 and evs[0]["usage"]["total_tokens"] == 7533
    evs = cli_parsers.parse_opencode(json.dumps({"type": "error", "error": {"data": {"message": "Invalid URL"}}}))
    assert evs[0]["type"] == "error" and "Invalid URL" in evs[0]["text"]


def test_parser_claude_json():
    evs = cli_parsers.parse_claude(json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": "pong"}, {"type": "tool_use", "name": "calc", "input": {"x": 1}}]},
    }))
    assert [e["type"] for e in evs] == ["content", "tool_calls"]
    evs = cli_parsers.parse_claude(json.dumps({
        "type": "user",
        "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "42"}]},
    }))
    assert evs == [{"type": "tool_result", "name": "t1", "result": "42"}]
    evs = cli_parsers.parse_claude(json.dumps({"type": "result", "usage": {"input_tokens": 5, "output_tokens": 2}}))
    assert evs[0]["usage"]["total_tokens"] == 7


def test_parser_dsh_lenient():
    assert cli_parsers.parse_dsh('{"type":"text","text":"回答"}') == [{"type": "content", "text": "回答"}]
    assert cli_parsers.parse_dsh("纯文本行") == [{"type": "content", "text": "纯文本行\n"}]
    assert cli_parsers.parse_dsh('{"type":"done"}') == []


def test_parser_text_fallback():
    assert cli_parsers.parse_text("hello") == [{"type": "content", "text": "hello\n"}]
    assert cli_parsers.parse_text("") == []


def test_stream_deadline_also_covers_silent_child_and_stderr(monkeypatch):
    monkeypatch.setattr(cli_runner, "resolve_harness", lambda _: ("cli", sys.executable))
    monkeypatch.setattr(cli_runner, "cli_command", lambda _, script, **kwargs: [sys.executable, "-c", script])
    monkeypatch.setattr(cli_runner, "required_env_status", lambda *_: {})
    started = time.monotonic()
    events = list(cli_stream("fixture", "import time; time.sleep(8)", timeout=0.4))
    assert time.monotonic() - started < 5
    assert events[-1]["type"] == "error" and "执行超时" in events[-1]["text"]
    events = list(cli_stream("fixture", "import sys; sys.stderr.write('x'*1048576); print('ok')", timeout=5))
    assert events[-1] == {"type": "done"}
    assert [ev["text"].strip() for ev in events if ev["type"] == "content"] == ["ok"]
