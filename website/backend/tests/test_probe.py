"""体验场探测与路由测试：裁判模型、在线状态与已安装 CLI。

运行：cd website/backend && .venv/Scripts/python -m pytest tests/test_probe.py -q
"""

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base, get_db
from app.models import VerifyLMSettings
from src.kb_core.llm_judge import JudgeConfig
from app.main import app
from app.services import harness_client as hc
from src.harness import cli_runner, probe, registry


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'probe.db').as_posix()}")
    Base.metadata.create_all(engine)

    def get_test_db():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, get_test_db)
    yield TestClient(app)
    engine.dispose()


@pytest.fixture
def gateway(monkeypatch):
    config = JudgeConfig("https://gateway.example/v1", "fixture-key", "team/judge")
    monkeypatch.setattr("app.api.active_config", lambda _: config)
    monkeypatch.setattr(probe, "_CACHE", {"data": None, "at": 0.0})
    monkeypatch.setattr(probe, "probe_harness", lambda key, _: {
        "mode": "cli" if key == "PI" else "api", "installed": key == "PI",
        "version": "fixture", "latency_ms": 1,
    })
    monkeypatch.setattr(probe, "probe_model_conn", lambda *_: {"ok": True, "model_listed": True})
    return config


def test_probe_contract(client, gateway, monkeypatch):
    calls = []

    def check(key, base, token, scheme, model):
        calls.append(model)
        return {"ok": True, "model_listed": True, "latency_ms": 1}

    monkeypatch.setattr(probe, "probe_model_conn", check)
    r = client.get("/api/v1/playground/probe")
    assert r.status_code == 200
    assert gateway.api_key not in r.text and gateway.base_url not in r.text
    data = r.json()
    assert data["model_status"] == "online"
    assert data["models"] == {"verify": {"ok": True, "model_id": gateway.model, "latency_ms": 1}}
    assert list(data["harnesses"]) == ["PI"]
    assert list(data["combos"]) == ["verify|PI"]
    assert client.get("/api/v1/playground/probe").json() == data
    assert calls == [gateway.model]
    monkeypatch.setattr("app.api.active_config", lambda _: JudgeConfig(
        gateway.base_url, gateway.api_key, "next-model",
    ))
    assert client.get("/api/v1/playground/probe").json()["models"]["verify"]["model_id"] == "next-model"
    assert calls == [gateway.model, "next-model"]


def test_stored_judge_overrides_environment(client, monkeypatch):
    monkeypatch.setenv("VERIFY_LM_MODEL", "old-model")
    with next(app.dependency_overrides[get_db]()) as db:
        db.add(VerifyLMSettings(id=1, revision=1, base_url="https://gateway.example/v1",
                                api_key="saved-key", model="saved-model", auth_scheme="Bearer"))
        db.commit()
    monkeypatch.setattr(probe, "probe_harness", lambda *_: {"mode": "api", "installed": False})
    monkeypatch.setattr(probe, "probe_model_conn", lambda *args: {
        "ok": args[2] == "saved-key", "model_listed": args[-1] == "saved-model",
    })
    data = client.get("/api/v1/playground/probe?force=1").json()
    assert data["models"]["verify"]["model_id"] == "saved-model"
    assert data["harnesses"] == {}


@pytest.mark.parametrize("configured,reachable,listed", [
    (False, False, False), (True, False, False), (True, True, False), (True, True, None),
])
def test_unavailable_judge_is_hidden_and_chat_is_blocked(client, gateway, monkeypatch, configured, reachable, listed):
    if not configured:
        monkeypatch.setattr("app.api.active_config", lambda _: JudgeConfig("", "", ""))
    monkeypatch.setattr(probe, "probe_model_conn", lambda *_: {
        "ok": reachable, "model_listed": listed, "error": "private gateway error",
    })
    r = client.get("/api/v1/playground/probe")
    assert r.json()["model_status"] == ("offline" if configured else "unconfigured")
    assert r.json()["models"] == r.json()["combos"] == {}
    assert gateway.model not in r.text and "private gateway error" not in r.text
    for harness, model, expected in [("PI", gateway.model, 503), ("AIDA", gateway.model, 422)]:
        r = client.post("/api/v1/playground/chat", json={"question": "ping", "model": model, "harness": harness})
        assert r.status_code == expected


def test_chat_rejects_stale_model_or_missing_cli(client, gateway):
    for harness, model, status in [("PI", "stale-model", 409), ("DSH", gateway.model, 422)]:
        r = client.post("/api/v1/playground/chat", json={"question": "ping", "model": model, "harness": harness})
        assert r.status_code == status


def test_harness_mode_resolution(tmp_path, monkeypatch):
    for key in ("OpenCode", "Claude Code", "PI", "DSH"):
        monkeypatch.setenv(registry.CMD_ENV[key], sys.executable)
        assert hc.resolve_harness(key) == ("cli", sys.executable)

    monkeypatch.setenv(registry.CMD_ENV["DSH"], str(tmp_path / "missing-dsh"))
    assert hc.resolve_harness("DSH") == ("api", "")

    for key in ("AICO", "AIDO", "AIDA"):
        assert hc.resolve_harness(key) == ("api", "")


def test_cli_stream_guard():
    # 未注册的 harness 无 CLI 模板 → error
    evs = list(cli_runner.cli_stream("AICO", "ping", "DS41 FLASH"))
    assert evs and evs[0]["type"] == "error"


def test_chat_passes_only_selected_judge_to_pi(client, gateway, monkeypatch):
    monkeypatch.setattr(hc, "resolve_harness", lambda _: ("cli", "pi"))

    def fake_stream(harness, question, **kwargs):
        assert harness == "PI"
        assert kwargs["env_overrides"]["VERIFY_LM_API_KEY"] == gateway.api_key
        assert kwargs["model_id"] == gateway.model
        path = Path(kwargs["pi_agent_dir"]) / "models.json"
        catalog = json.loads(path.read_text(encoding="utf-8"))["providers"]["volc"]
        assert catalog["apiKey"] == "VERIFY_LM_API_KEY"
        assert catalog["baseUrl"] == gateway.base_url
        assert [model["id"] for model in catalog["models"]] == [gateway.model]
        yield {"type": "content", "text": "pong"}
        yield {"type": "done"}

    monkeypatch.setattr(hc, "cli_stream", fake_stream)
    r = client.post("/api/v1/playground/chat", json={"question": "ping", "model": gateway.model, "harness": "PI"})
    assert r.status_code == 200 and "text/event-stream" in r.headers["content-type"]
    assert "pong" in r.text


@pytest.mark.parametrize("name", ["DSH", "OpenCode", "Claude Code"])
def test_cli_model_binding(gateway, monkeypatch, name):
    monkeypatch.setattr(hc, "resolve_harness", lambda _: ("cli", "fixture"))

    def fake_stream(harness, question, **kwargs):
        env = kwargs["env_overrides"]
        assert kwargs["model_id"] == gateway.model
        if harness == "Claude Code":
            assert env == {"ANTHROPIC_MODEL": gateway.model}
        else:
            assert env["VERIFY_LM_MODEL"] == gateway.model
            if harness == "OpenCode":
                config = json.loads(Path(env["OPENCODE_CONFIG"]).read_text(encoding="utf-8"))
                assert list(config["provider"]["volc"]["models"]) == [gateway.model]
        yield {"type": "done"}

    monkeypatch.setattr(hc, "cli_stream", fake_stream)
    assert list(hc.stream_answer(name, "ping", gateway=gateway)) == [{"type": "done"}]
