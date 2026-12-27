"""CLI 子进程执行器：统一 ChatEvent 流。

设计要点：
  - subprocess 列表参数（shell=False）：无 shell 注入面
  - 显式 utf-8 / errors=replace：兼容中文与 Windows 控制台
  - 超时 kill：防止 CLI 挂起拖垮评测与网站
  - stdout 文本行 → content 事件；后续可按各 CLI 的 stream-json 细化 thinking/tool
  - usage 未知时粗估（CLI 模式多数不回 token 数）
"""

import subprocess
from tempfile import TemporaryFile
from threading import Timer

from .cli_parsers import get_parser
from .registry import PARSER_BY_HARNESS, apply_env_defaults, cli_command, required_env_status, resolve_harness
from .paths import REPO_ROOT, child_env

RUN_TIMEOUT = 180


def cli_stream(harness: str, question: str, model_label: str = "", timeout: int = RUN_TIMEOUT, model_id: str = "",
               *, pi_agent_dir: str | None = None, env_overrides: dict | None = None):
    """同步流式执行 CLI，产出 ChatEvent dict。"""
    mode, path = resolve_harness(harness)
    if mode != "cli" or not path:
        yield {"type": "error", "text": f"{harness} CLI 不可用"}
        return
    yield {"type": "note", "text": f"经 {harness} CLI 真实调用" + (f"，模型 {model_label}" if model_label else "")}
    if env_overrides is None:
        apply_env_defaults(harness)
    env = child_env()
    if env_overrides is not None:
        env.update(env_overrides)
        apply_env_defaults(harness, env)
    if harness == "DSH":
        env["VERIFY_LM_MODEL"] = model_id or env.get("VERIFY_LM_MODEL") or "deepseek-v4.1-flash"
    missing = required_env_status(harness, env)
    if missing:
        for name, spec in missing.items():
            yield {"type": "error", "text": f"{harness} 缺少环境变量 {name}：{spec.get('hint', '')}。请在 .env（本地开发在 docker/.env）中添加一行：{name}=<值>"}
        return
    cmd = cli_command(harness, question, cli_override=path, model=model_id)
    if cmd is None:
        yield {"type": "error", "text": f"{harness} CLI 已安装但未定义调用模板（如 DSH 需先配置 profile），请在 registry.py 补充 CLI_TEMPLATE"}
        return
    # Windows 的 .cmd/.bat 包装需要经 cmd.exe 执行（CreateProcess 不直接支持）
    if path.lower().endswith((".cmd", ".bat")):
        cmd = ["cmd", "/c", *cmd]
    parser = get_parser(PARSER_BY_HARNESS.get(harness, "text"))
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if harness == "PI" and pi_agent_dir is not None:
        env["PI_CODING_AGENT_DIR"] = pi_agent_dir
    # A pipe for unread diagnostics can block the producer before stdout reaches EOF.
    with TemporaryFile() as errors:
        try:
            proc = subprocess.Popen(cmd, cwd=REPO_ROOT, stdout=subprocess.PIPE, stderr=errors,
                                    text=True, encoding="utf-8", errors="replace", env=env)
        except OSError as error:
            yield {"type": "error", "text": f"CLI 启动失败: {error}"}
            return

        def expire():
            nonlocal timed_out
            if proc.poll() is None:
                timed_out = True
                proc.kill()

        timed_out = False
        produced, seen = 0, set()
        timer = Timer(timeout, expire)
        timer.daemon = True
        with proc:
            timer.start()
            try:
                for line in proc.stdout:
                    if line.strip():
                        for event in parser(line.rstrip("\n")):
                            seen.add(event.get("type"))
                            if event.get("type") == "content":
                                produced += len(event.get("text", ""))
                            yield event
                code = proc.wait()
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
        if timed_out:
            yield {"type": "error", "text": f"{harness} CLI 执行超时（{timeout}s）"}
        elif "error" in seen:
            return
        elif code:
            errors.seek(0)
            detail = errors.read(4096).decode("utf-8", "replace").strip()[:300]
            yield {"type": "error", "text": f"CLI 退出码 {code}" + (f"：{detail}" if detail else "")}
        elif not produced:
            yield {"type": "error", "text": f"{harness} CLI 无输出"}
        else:
            if "usage" not in seen:
                tokens = max(1, produced // 2)
                yield {"type": "usage", "usage": {"estimated": True, "prompt_tokens": 0,
                                                  "completion_tokens": tokens, "total_tokens": tokens}}
            yield {"type": "done"}
