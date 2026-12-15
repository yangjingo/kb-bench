"""体验场使用当前 Verify LM 和已安装的 Harness CLI。"""

from tempfile import TemporaryDirectory

from src.harness import HARNESS_CLI, cli_stream, probe_matrix, provider_config, resolve_harness
from src.kb_core.identity import digest
from src.kb_core.llm_judge import JudgeConfig, JudgeUnavailable

from ..verify_lm import gateway_env


def probe_all(*, gateway: JudgeConfig, force: bool = False) -> dict:
    """只探测当前裁判。返回公开信息，不向浏览器传递网关地址、凭据或原始错误。"""
    try:
        gateway.binding()
        configured = not gateway.api_key.startswith("<") and gateway.api_key not in gateway.model
    except JudgeUnavailable:
        configured = False
    conns = {"verify": {"base": gateway.base_url, "key": gateway.api_key, "scheme": gateway.auth_scheme,
                        "model_id": gateway.model}} if configured else {}
    matrix = probe_matrix(conns, list(HARNESS_CLI), force=force, cache_key=digest(conns))
    check = matrix["models"].get("verify", {})
    online = check.get("ok") and check.get("model_listed") is True
    harnesses = {key: item for key, item in matrix["harnesses"].items()
                 if key in HARNESS_CLI and item["mode"] == "cli" and item["installed"]}
    return {
        "model_status": "online" if online else "offline" if configured else "unconfigured",
        "models": {"verify": {"ok": True, "model_id": gateway.model,
                              "latency_ms": check.get("latency_ms")}} if online else {},
        "harnesses": harnesses,
        "combos": {f"verify|{key}": matrix["combos"][f"verify|{key}"] for key in harnesses} if online else {},
        "checked_at": matrix["checked_at"], "ttl": matrix["ttl"],
    }


def stream_answer(harness: str, question: str, *, gateway: JudgeConfig):
    """同一请求的模型、网关和子进程配置来自同一份裁判设置。"""
    if harness not in HARNESS_CLI or resolve_harness(harness)[0] != "cli":
        yield {"type": "error", "text": "该 CLI 不可用，请重新检测。"}
        return

    models = [{"id": gateway.model, "label": gateway.model}]
    env = {**gateway_env(gateway), "VERIFY_LM_MODEL": gateway.model}
    with TemporaryDirectory(prefix="kb-playground-") as directory:
        options = {}
        if harness == "PI":
            options["pi_agent_dir"] = provider_config.ensure_pi_agent_dir(
                models, gateway.base_url, directory=directory,
            )
        elif harness == "OpenCode":
            env["OPENCODE_CONFIG"] = provider_config.ensure_opencode_config(models, directory=directory)
        elif harness == "DSH":
            env["DEEPSEEK_API_KEY"] = gateway.api_key
        elif harness == "Claude Code":
            # Claude 使用独立的 Anthropic 协议凭据，不能把裁判网关密钥转发到另一个端点。
            env = {"ANTHROPIC_MODEL": gateway.model}
        yield from cli_stream(harness, question, model_label=gateway.model, model_id=gateway.model,
                              env_overrides=env, **options)
