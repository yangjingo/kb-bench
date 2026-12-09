"""可达性探测 + Harness 路由测试：契约 / 降级逻辑 / CLI 白名单。

运行：cd website/backend && .venv/Scripts/python -m pytest tests/test_probe.py -q
"""

import json

from fastapi.testclient import TestClient

from app.main import app
from app.services import harness_client as hc
from src.harness import cli_runner

client = TestClient(app)


def test_probe_contract():
    r = client.get("/api/v1/playground/probe")
    assert r.status_code == 200
    data = r.json()
    for key in ("models", "harnesses", "combos", "checked_at", "ttl"):
        assert key in data
    # 模型侧：enabled 模型全部有探测结果
    assert set(data["models"]) == {"dsv41", "glm51", "qwen4", "minimax", "kimi"}
    for m in data["models"].values():
        assert set(m) >= {"ok", "latency_ms", "error"}
    # Harness 侧：mode ∈ cli|api，未装 CLI → installed False
    assert set(data["harnesses"]) >= {"PI", "OpenCode", "DSH", "AICO", "AIDO", "AIDA", "Claude Code"}
    for h in data["harnesses"].values():
        assert h["mode"] in ("cli", "api")
    # 组合矩阵 = 模型 × harness
    assert len(data["combos"]) == len(data["models"]) * len(data["harnesses"])
    # 缓存生效：连续两次 checked_at 一致
    r2 = client.get("/api/v1/playground/probe")
    assert r2.json()["checked_at"] == data["checked_at"]


def test_harness_mode_resolution():
    # 注册表解析返回二元组 (mode, path)；OpenCode/Claude 为项目依赖必装
    for key in ("OpenCode", "Claude Code"):
        mode, path = hc.resolve_harness(key)
        assert mode == "cli" and path
    # PI/DSH 视本机安装情况：装了走真实 CLI，未装诚实降级 API 直连
    for key in ("PI", "DSH"):
        mode, path = hc.resolve_harness(key)
        assert len((mode, path)) == 2 and mode in ("cli", "api")
    # 预留 harness 恒 api 直连
    for key in ("AICO", "AIDO", "AIDA"):
        assert hc.resolve_harness(key) == ("api", "")


def test_cli_stream_guard():
    # 预留 harness 无 CLI 模板 → error
    evs = list(cli_runner.cli_stream("AICO", "ping", "DS41 FLASH"))
    assert evs and evs[0]["type"] == "error"


def test_chat_route_fallback_note():
    # PI 全局 CLI 真实调用，note 先行
    r = client.post(
        "/api/v1/playground/chat",
        json={"question": "只回答：pong", "model": "dsv41", "harness": "PI"},
    )
    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]
    first = next(
        json.loads(line[5:].strip())
        for line in r.text.split("\n\n")
        if line.startswith("data:") and line[5:].strip()
    )
    assert first["type"] == "note"
    assert "CLI" in first["text"]
