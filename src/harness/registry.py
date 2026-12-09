"""Harness 注册表：键 → 执行模式与 CLI 命令模板。

mode：
  cli      → 本机装有 CLI，子进程真实调用（kb_harness_cli_stream）
  api      → 无 CLI / 预留 HTTP，走 OpenAI 兼容直连（调用方自行接模型网关）
CLI 路径可用环境变量 KB_HARNESS_<KEY>_CMD 覆盖（空格转下划线）。
"""

import os
import shutil

from .paths import FRONTEND_NM, ROOT_NM

HARNESS_CLI: dict[str, str] = {
    "PI": "pi",
    "OpenCode": "opencode",
    "DSH": "dsh",
    "Claude Code": "claude",
}
HARNESS_RESERVED = ("AICO", "AIDO", "AIDA")

CMD_ENV = {k: f"KB_HARNESS_{k.replace(' ', '_').upper()}_CMD" for k in HARNESS_CLI}

CLAUDE_ARK_BASE = "https://ark.cn-beijing.volces.com/api/compatible"
CLAUDE_ARK_MODEL = "volcengine/deepseek-v4.1-flash"

# 环境变量启动说明：每个 harness 的凭据需求与 .env 填写指引。
# env 值为默认值（可直接用）；required=True 的键缺失时 cli_stream 给出精确引导。
HARNESS_META: dict[str, dict] = {
    "OpenCode": {
        "install": "npm i -g opencode-ai（Windows 补装 opencode-windows-x64）",
        "env": {},  # 模型凭据经 opencode.json（provider_config）注入，无需额外 env
    },
    "PI": {
        "install": "npm i -g --ignore-scripts @earendil-works/pi-coding-agent",
        "env": {},  # 经 .pi-agent/models.json 注入
    },
    "DSH": {
        "install": "npm i -g @deepseek-ai/dsh",
        "note": "headless profile：单问即退出",
        "env": {
            "DEEPSEEK_API_KEY": {
                "default": "",
                "required": True,
                "hint": "DeepSeek 官方 API Key（platform.deepseek.com），填入 .env 后 DSH headless 即真实推理",
            },
        },
    },
    "Claude Code": {
        "install": "npm i -g @anthropic-ai/claude-code && node <pkg>/install.cjs",
        "note": "官方 Anthropic 兼容端点，env 齐备即免 /login",
        "env": {
            "ANTHROPIC_BASE_URL": {
                "default": CLAUDE_ARK_BASE,
                "required": False,
                "hint": "火山方舟 Anthropic 兼容端点（默认值即可）",
            },
            "ANTHROPIC_AUTH_TOKEN": {
                "default": "",
                "required": True,
                "hint": "方舟控制台 API Key（ark.volcengine.com/region:cn-beijing/apikey）；注意 apigateway 网关 key 不通用",
            },
            "ANTHROPIC_MODEL": {
                "default": CLAUDE_ARK_MODEL,
                "required": False,
                "hint": "方舟 Model ID（默认 deepseek-v4.1-flash）",
            },
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": {
                "default": "1",
                "required": False,
                "hint": "关闭后台遥测，避免额度静默消耗",
            },
        },
    },
}


def required_env_status(key: str, environ: dict | None = None) -> dict[str, dict]:
    """返回该 harness 缺失的必需环境变量：{name: hint}。带默认值的键自动补齐不视为缺失。"""
    env = dict(os.environ if environ is None else environ)
    meta = HARNESS_META.get(key) or {}
    missing: dict[str, dict] = {}
    for name, spec in (meta.get("env") or {}).items():
        if not spec.get("required"):
            continue
        if not env.get(name) and not spec.get("default"):
            missing[name] = spec
    return missing


def apply_env_defaults(key: str, environ: dict | None = None) -> None:
    """把带默认值的环境变量补进进程环境（用户显式设置的优先，setdefault 语义）。"""
    env = os.environ if environ is None else environ
    meta = HARNESS_META.get(key) or {}
    for name, spec in (meta.get("env") or {}).items():
        default = str(spec.get("default") or "")
        if default and not env.get(name):
            env[name] = default
# argv 模板：{cli} 与 {q} 占位；列表参数交给 subprocess（shell=False），无注入风险
CLI_TEMPLATE: dict[str, list[str]] = {
    # {model} 为 provider 内模型短名（provider 配置见 provider_config.py，名固定 volc）
    # 全部 CLI 使用各自的 JSON 事件流模式（流式），解析器见 PARSER_BY_HARNESS
    "PI": ["{cli}", "--mode", "json", "-p", "{q}", "--model", "volc/{model}"],
    "OpenCode": ["{cli}", "run", "--format", "json", "-m", "volc/{model}", "{q}"],
    # DSH：headless 单问（--patch 覆盖 baseURL 到火山 Anthropic 兼容端点；凭据 DEEPSEEK_API_KEY）
    "DSH": ["{cli}", "--profile", "headless", "--patch", "{patch}", "--json", "{q}"],
    "Claude Code": ["{cli}", "-p", "{q}", "--output-format", "stream-json", "--verbose"],
}

# 每个 harness 的 stdout 解析器（cli_parsers.PARSERS 键）
PARSER_BY_HARNESS: dict[str, str] = {
    "PI": "pi-json",
    "OpenCode": "opencode-json",
    "DSH": "dsh-json",
    "Claude Code": "claude-json",
}


def cli_command(harness: str, question: str, cli_override: str | None = None, model: str = "") -> list[str] | None:
    """渲染 CLI argv；未注册 CLI 的 harness 返回 None。"""
    template = CLI_TEMPLATE.get(harness)
    if template is None:
        return None
    cli = cli_override or os.environ.get(CMD_ENV.get(harness, ""), "") or HARNESS_CLI[harness]
    patch = ""
    if harness == "DSH":
        patch = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dsh-volc.patch.yml")
    return [
        part.replace("{cli}", cli).replace("{q}", question).replace("{model}", model).replace("{patch}", patch)
        for part in template
    ]


def resolve_harness(key: str) -> tuple[str, str]:
    """返回 (mode, cli_path)。

    解析优先级：环境变量覆盖 → 系统 PATH → 项目 npm node_modules。
    CLI 未安装时诚实降级 ("api", "")（走 HARNESS_PRESETS API 直连，不冒充真实 CLI）；
    预留 harness 恒 ("api", "")。
    """
    if key in HARNESS_RESERVED:
        return "api", ""
    cli = os.environ.get(CMD_ENV.get(key, ""), "") or HARNESS_CLI.get(key, "")
    path = shutil.which(cli) if cli else None
    if not path and cli:
        path = _find_npm_cli(cli)
    if path:
        return "cli", path
    return "api", ""


def _find_npm_cli(cli: str) -> str | None:
    """在项目 npm 依赖中定位 CLI（本地安装的包不在系统 PATH）。

    优先级：平台包真身（npm 原生二进制包结构）→ node_modules/.bin shim
    （opencode 的 .bin shim 指向包内下载 stub，平台真身更可靠）。
    """
    platform_bins: dict[str, list[str]] = {
        "opencode": [
            "opencode-windows-x64/bin/opencode.exe",
            "opencode-darwin-arm64/bin/opencode",
            "opencode-linux-x64/bin/opencode",
        ],
        "claude": [
            "@anthropic-ai/claude-code/bin/claude.exe",
            "@anthropic-ai/claude-code/bin/claude",
        ],
    }
    for rel in platform_bins.get(cli, []):
        p = os.path.join(FRONTEND_NM, rel)
        if os.path.isfile(p):
            return p
    exts = [".cmd", ".exe", ""] if os.name == "nt" else ["", ".sh"]
    for nm in (FRONTEND_NM, ROOT_NM):
        for ext in exts:
            p = os.path.join(nm, ".bin", cli + ext)
            if os.path.isfile(p):
                return p
    return None


def harness_mode(key: str) -> tuple[str, str]:
    """兼容出口：返回 (mode, cli_path)。"""
    return resolve_harness(key)
