"""路径与环境：仓库根定位 + 子进程 XDG 目录修复。

公司管控机器常对用户主目录子路径（~/.cache、~/.local/state 等）禁止 mkdir，
而 opencode/claude 等现代 CLI 遵循 XDG 目录规范。child_env() 在未显式配置时
把 XDG_* 重定向到仓库内 .xdg/（可写），子进程即可正常启动。
"""

import os

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
FRONTEND_NM = os.path.join(REPO_ROOT, "website", "frontend", "node_modules")
ROOT_NM = os.path.join(REPO_ROOT, "node_modules")
XDG_DIR = os.path.join(REPO_ROOT, ".xdg")
PI_AGENT_DIR = os.path.join(REPO_ROOT, ".pi-agent")
OPENCODE_JSON = os.path.join(REPO_ROOT, "opencode.json")

# .env 双路径解析：仓库根优先（容器内 docker/.env 挂载为 /app/.env），
# 其次 docker/.env（本地开发布局：配置已迁入 docker/）。都不存在时指向仓库根（错误提示锚点）。
ENV_CANDIDATES = (
    os.path.join(REPO_ROOT, ".env"),
    os.path.join(REPO_ROOT, "docker", ".env"),
)
ENV_PATH = next((p for p in ENV_CANDIDATES if os.path.exists(p)), ENV_CANDIDATES[0])

def load_env_file(path: str = ENV_PATH, *, only=None) -> None:
    """把 .env 注入进程环境（setdefault：真实环境变量优先于文件）。幂等。"""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if only is None or k.strip() in only:
                    os.environ.setdefault(k.strip(), v.strip())

XDG_KEYS = ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME")
XDG_SUB = {
    "XDG_DATA_HOME": "data",
    "XDG_STATE_HOME": "state",
    "XDG_CACHE_HOME": "cache",
    "XDG_CONFIG_HOME": "config",
}

# 凭据类环境变量透传白名单：.env（经后端 expose）存在即注入子进程
CREDENTIAL_ENV_KEYS = (
    "DEEPSEEK_API_KEY",          # DSH headless / DeepSeek 官方 API
    "ANTHROPIC_API_KEY",         # Claude Code（Anthropic 协议网关）
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "OPENAI_API_KEY",            # OpenAI 兼容网关（部分 CLI 识别）
    "OPENAI_BASE_URL",
)


def child_env() -> dict:
    """子进程环境：继承当前环境；XDG_* 未显式设置时指向仓库 .xdg/（自动建目录）。"""
    env = dict(os.environ)
    for key, sub in XDG_SUB.items():
        if not env.get(key):
            target = os.path.join(XDG_DIR, sub)
            os.makedirs(target, exist_ok=True)
            env[key] = target
    # DSH：主目录 ~/.dsh 在管控机器常不可写 → 重定向到仓库内可写 home
    if not env.get("DSH_HOME"):
        dsh_home = os.path.join(REPO_ROOT, ".dsh-home")
        os.makedirs(dsh_home, exist_ok=True)
        env["DSH_HOME"] = dsh_home
    # PI：agent 目录 ~/.pi/agent 同理 → 重定向到仓库内 .pi-agent（models.json 亦在此）
    if not env.get("PI_CODING_AGENT_DIR"):
        os.makedirs(PI_AGENT_DIR, exist_ok=True)
        env["PI_CODING_AGENT_DIR"] = PI_AGENT_DIR
    return env


def expose_gateway_env(base: str, key: str) -> None:
    """把模型网关配置注入进程环境（供 CLI 配置 ${ENV} 插值与子进程继承）。幂等。"""
    os.environ.setdefault("VERIFY_LM_BASE_URL", base)
    os.environ.setdefault("VERIFY_LM_API_KEY", key)
    os.environ.setdefault("PI_CODING_AGENT_DIR", PI_AGENT_DIR)


def expose_credential_env(values: dict) -> None:
    """按白名单透传凭据/端点变量（.env → 进程环境 → CLI 子进程）。幂等。"""
    for key in CREDENTIAL_ENV_KEYS:
        val = values.get(key)
        if val:
            os.environ.setdefault(key, str(val))
