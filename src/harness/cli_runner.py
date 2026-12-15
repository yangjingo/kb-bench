"""CLI 子进程执行器：统一 ChatEvent 流。

设计要点：
  - subprocess 列表参数（shell=False）：无 shell 注入面
  - 显式 utf-8 / errors=replace：兼容中文与 Windows 控制台
  - 超时 kill：防止 CLI 挂起拖垮评测与网站
  - stdout 文本行 → content 事件；后续可按各 CLI 的 stream-json 细化 thinking/tool
  - usage 未知时粗估（CLI 模式多数不回 token 数）
"""

import subprocess
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))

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
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=REPO_ROOT,  # opencode 读取项目根 opencode.json provider 配置
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
    except OSError as e:
        yield {"type": "error", "text": f"CLI 启动失败: {e}"}
        return
    assert proc.stdout is not None
    produced = 0
    saw_usage = False
    saw_error = False
    try:
        for line in proc.stdout:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            for ev in parser(line):
                if ev.get("type") == "usage":
                    saw_usage = True
                    # PI 每次 message_update 携带累计 usage：持续透传，前端覆盖显示
                if ev.get("type") == "content":
                    produced += len(ev.get("text", ""))
                if ev.get("type") == "error":
                    saw_error = True
                yield ev
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        yield {"type": "error", "text": f"{harness} CLI 执行超时（{timeout}s）"}
        return
    if saw_error:
        return
    if code != 0:
        err = (proc.stderr.read() if proc.stderr else "").strip()[:300]
        yield {"type": "error", "text": f"CLI 退出码 {code}" + (f"：{err}" if err else "")}
        return
    if produced == 0:
        yield {"type": "error", "text": f"{harness} CLI 无输出"}
        return
    if not saw_usage:
        yield {
            "type": "usage",
            "usage": {
                "estimated": True,
                "prompt_tokens": 0,
                "completion_tokens": max(1, produced // 2),
                "total_tokens": max(1, produced // 2),
            },
        }
    yield {"type": "done"}
