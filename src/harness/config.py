"""管线模型配置：统一从根目录 .env 读取。

支持多套 MaaS（.env 中注释切换，同一组 SYNTH_LM_* / VERIFY_LM_* 键）：
  方案A 火山 API 网关（当前生效） —— 标准 OpenAI 兼容接口
  方案B MiniMax 直连（备份） —— Bearer 鉴权
  方案C 内部 vLLM（备选） —— 推理模型，EXTRA_BODY 关 thinking
"""

import json
import os
from dataclasses import dataclass

from dotenv import load_dotenv

from src.harness.paths import ENV_PATH

load_dotenv(ENV_PATH)  # 仓库根 .env 或 docker/.env（配置已迁入 docker/，容器内挂载为根 .env）


def project_root() -> str:
    """仓库根目录（所有路径的唯一锚点，env PROJECT_ROOT 可覆盖）。"""
    default = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # src/synth/config.py → 根
    return os.getenv("PROJECT_ROOT", default)


@dataclass
class LMConfig:
    base_url: str
    api_key: str
    model: str
    temperature: float = 0.0
    auth_scheme: str = "Bearer"  # Bearer | ApiKey
    extra_body: dict | None = None  # 追加到请求体（如推理模型关 thinking）

    def as_dspy(self) -> dict:
        """供 dspy.LM(**cfg.as_dspy()) 使用。"""
        cfg = {
            "model": f"openai/{self.model}",
            "api_base": self.base_url,
            "api_key": self.api_key,
            "temperature": self.temperature,
            "model_type": "chat",  # 强制走 openai_chat provider（chat/completions + messages），避免 Responses API 路由
        }
        if self.auth_scheme and self.auth_scheme != "Bearer":
            cfg["extra_headers"] = {"Authorization": f"{self.auth_scheme} {self.api_key}"}
        if self.extra_body:
            cfg["extra_body"] = self.extra_body
        return cfg


def synth_lm() -> LMConfig:
    """出题模型（合成策略 C1~C5）。"""
    return LMConfig(
        base_url=os.getenv("SYNTH_LM_BASE_URL", ""),
        api_key=os.getenv("SYNTH_LM_API_KEY", ""),
        model=os.getenv("SYNTH_LM_MODEL", ""),
        temperature=float(os.getenv("SYNTH_LM_TEMPERATURE", "0.7")),
        auth_scheme=os.getenv("SYNTH_LM_AUTH_SCHEME", "Bearer"),
        extra_body=json.loads(os.getenv("SYNTH_LM_EXTRA_BODY") or "null") or None,
    )


def verify_lm() -> LMConfig:
    """盲答/裁判模型（尽量与出题不同代际，弱化同源共谋）。

    ⚠️ extra_body 陷阱（2026-12-03 实测，内网 vLLM Qwen）：dspy 3.5 里只要 LM 配置带
    `extra_body`，路由就会落到 LiteLLM 引擎；而本环境未安装 litellm，一旦设置就报
    `ImportError: litellm is required`。因此内网 vLLM 请**不要**设 `*_EXTRA_BODY`，
    用 `chat_template_kwargs.enable_thinking` 关 thinking 的做法在 dspy 通道下不可用。
    """
    return LMConfig(
        base_url=os.getenv("VERIFY_LM_BASE_URL", os.getenv("SYNTH_LM_BASE_URL", "")),
        api_key=os.getenv("VERIFY_LM_API_KEY", os.getenv("SYNTH_LM_API_KEY", "")),
        model=os.getenv("VERIFY_LM_MODEL", ""),
        temperature=0.0,
        auth_scheme=os.getenv("VERIFY_LM_AUTH_SCHEME", "Bearer"),
        extra_body=json.loads(os.getenv("VERIFY_LM_EXTRA_BODY") or "null") or None,
    )


def eval_output_dir() -> str:
    """候选工作目录 = 当前开发版本目录（随工作版本推进更新）。"""
    return os.getenv(
        "EVAL_OUTPUT_DIR",
        os.path.join(project_root(), "benchmark", "knowledge", "versions", "v0.1.1"),
    )


def mlflow_tracking_uri() -> str:
    return os.getenv("MLFLOW_TRACKING_URI", "sqlite:///" + os.path.join(project_root(), "mlflow.db"))


def mlflow_artifact_root() -> str:
    return os.getenv("MLFLOW_ARTIFACT_ROOT", os.path.join(project_root(), "mlartifacts"))


def mlflow_experiment() -> str:
    return os.getenv("MLFLOW_EXPERIMENT", "zhisuan-evalset-synth")
