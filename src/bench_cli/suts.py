"""SUT（被测系统）工厂：Model × Agent(Harness) × KB 三轴组合。

轴定义（对齐 harbor 的 dataset×agent×model 语义 + evalscope 的 model 参数面）：
  Agent  -a        执行器：agentic-rag（内置 DSPy ReAct-lite）/ kb-qa（KB 端到端 QA）
                   / claude-code / opencode / pi / dsh（Agent Harness CLI）
  KB     --kb      知识源：local（本地文件索引，检索型）/ weknora（远程 KB，QA 型）/ none
  Model  -m        模型：harness 经 CLI 模板 volc/{model} 注入；内置 agent 覆盖 DSPy LM

统一契约：SUT.answer(question) -> dict{answer, steps, queries, chunk_ids, evidences, error}
评测循环只认这个契约；重依赖（dspy / mlflow）一律 lazy import，harness 模式零模型依赖。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from src.harness.registry import CMD_ENV

BUILTIN_AGENTS = ("agentic-rag", "kb-qa")

# CLI slug → registry key（registry 的 key 带空格，CLI 用 slug）
HARNESS_SLUGS: dict[str, str] = {
    "pi": "PI",
    "opencode": "OpenCode",
    "dsh": "DSH",
    "claude-code": "Claude Code",
    "claude": "Claude Code",
}

KB_CHOICES = ("local", "weknora", "none")

_HARNESS_TIMEOUT = 180


def agent_choices() -> list[str]:
    return list(BUILTIN_AGENTS) + sorted(dict.fromkeys(HARNESS_SLUGS))


def is_harness(name: str) -> bool:
    return name in HARNESS_SLUGS


def harness_env_var(key: str) -> str:
    """harness CLI 路径的环境变量覆盖名（KB_HARNESS_<KEY>_CMD）。"""
    return CMD_ENV.get(key, "")


# ---------------------------------------------------------------- Model 轴


@dataclass
class ModelConfig:
    """evalscope 风格的模型配置面：model / 别名 / 网关 / 生成参数。"""

    model: str = ""
    model_id: str = ""
    api_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    args: dict = field(default_factory=dict)

    def label(self) -> str:
        return self.model_id or self.model or "(harness/default)"

    def resolved_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        return os.getenv(self.api_key_env, "") if self.api_key_env else ""

    def as_dspy_kwargs(self) -> dict:
        """构造 dspy.LM kwargs；未显式给网关+模型时回退 .env 的 VERIFY_LM。"""
        if not (self.model and self.api_url):
        from harness.config import verify_lm

            return verify_lm().as_dspy()
        kwargs: dict = {
            "model": f"openai/{self.model}",
            "api_base": self.api_url,
            "api_key": self.resolved_api_key() or "EMPTY",
        }
        kwargs.update(self.args)
        return kwargs

    def as_dict(self) -> dict:
        return {
            "model": self.model,
            "model_id": self.model_id,
            "api_url": self.api_url,
            "api_key_env": self.api_key_env,
            "args": self.args,
        }


# ---------------------------------------------------------------- KB 轴


def build_kb(name: str, kb_args: dict | None = None):
    """按 KB 名构造知识源实例；none 返回 None。参数字典直接透传构造器。"""
    kb_args = dict(kb_args or {})
    if name == "none":
        return None
    if name == "local":
        from kb.local_index import KBIndex
        from harness.config import project_root

        kb_root = kb_args.pop("kb_root", "") or (
            project_root() / "knowledge" / "kb" / "zhisuan-wp-atlas850e-v5"
        )
        return KBIndex(kb_root)
    if name == "weknora":
        from kb import create_kb

        return create_kb("weknora", **kb_args)
    raise KeyError(f"未知 KB: {name}（可选: {KB_CHOICES}）")


# ---------------------------------------------------------------- Agent 轴


class HarnessCliSUT:
    """被测执行器 = Agent Harness 的非交互 CLI（model 经 CLI 模板 {model} 注入）。"""

    kind = "harness-cli"

    def __init__(self, slug: str, model_cfg: ModelConfig | None = None, timeout: int = _HARNESS_TIMEOUT):
        from src.harness.registry import resolve_harness

        self.slug = slug
        self.key = HARNESS_SLUGS[slug]
        self.model_cfg = model_cfg or ModelConfig()
        self.timeout = timeout
        mode, path = resolve_harness(self.key)
        if mode != "cli" or not path:
            raise RuntimeError(f"{self.key} CLI 不可用（安装或用 KB_HARNESS_*_CMD 指定路径）")
        self.path = path
        # PI/Opencode 的网关 provider 配置（models.json / opencode.json）幂等生成
        from src.harness.provider_config import ensure_opencode_config, ensure_pi_agent_dir

        short = (self.model_cfg.model_id or "").rsplit("/", 1)[-1]
        models = [{"id": short, "model_id": self.model_cfg.model_id or "", "label": self.model_cfg.label()}]
        ensure_pi_agent_dir(models, base_url=self.model_cfg.api_url)
        ensure_opencode_config(models)

    def label(self) -> str:
        return f"{self.key}（Harness CLI × {self.model_cfg.label()}）"

    def describe_line(self) -> str:
        tag = "真实 CLI"
        return f"{self.key} CLI · {tag} · model={self.model_cfg.label()} · 单题超时 {self.timeout}s"

    def answer(self, question: str) -> dict:
        from src.harness.cli_runner import cli_stream

        parts: list[str] = []
        error = ""
        for ev in cli_stream(
            self.key, question, model_label=self.model_cfg.label(),
            timeout=self.timeout, model_id=self.model_cfg.model,
        ):
            etype = ev.get("type")
            if etype == "content":
                parts.append(ev.get("text", ""))
            elif etype == "error":
                error = ev.get("text", "")
        answer = "".join(parts).strip()
        if error and answer:
            error = f"{error}（已捕获部分输出）"
        return {
            "answer": answer,
            "steps": 1,
            "queries": [question],
            "chunk_ids": [],
            "evidences": [],
            "error": error,
        }


class AgenticRagSUT:
    """内置基线：KB 检索 + DSPy ReAct-lite 循环（需要检索型 KB）。"""

    kind = "rag-baseline"

    def __init__(
        self, kb, model_cfg: ModelConfig | None = None,
        top_k: int = 3, max_steps: int = 3, use_mlflow: bool = True,
    ):
        import dspy

        from src.harness.rag_baseline import AgenticRAG

        if kb is None:
            raise ValueError("agentic-rag 需要检索型 KB（--kb local），不能为 none")
        self.model_cfg = model_cfg or ModelConfig()
        dspy.configure(lm=dspy.LM(**self.model_cfg.as_dspy_kwargs()))
        if use_mlflow:
            self._setup_mlflow()
        self.kb = kb
        self.sut = AgenticRAG(kb, top_k=top_k, max_steps=max_steps)
        self.top_k, self.max_steps = top_k, max_steps

    @staticmethod
    def _setup_mlflow() -> None:
        from harness.config import mlflow_artifact_root, mlflow_experiment, mlflow_tracking_uri

        try:
            import mlflow

            mlflow.set_tracking_uri(mlflow_tracking_uri())
            try:
                mlflow.create_experiment(
                    mlflow_experiment() + "-harness", artifact_location=mlflow_artifact_root()
                )
            except Exception:  # noqa: BLE001
                pass
            mlflow.set_experiment(mlflow_experiment() + "-harness")
            mlflow.dspy.autolog(log_traces=True)
            print("[mlflow] tracing enabled", flush=True)
        except Exception as e:  # noqa: BLE001
            print("[mlflow] disabled: " + str(e)[:120], flush=True)

    def label(self) -> str:
        return f"AgenticRAG（{self.model_cfg.label()}）"

    def describe_line(self) -> str:
        return f"AgenticRAG · model={self.model_cfg.label()} · top_k={self.top_k} · max_steps={self.max_steps}"

    def answer(self, question: str) -> dict:
        from harness.textutil import net_retry

        pred = net_retry(lambda: self.sut(question=question))
        evidences = [self.kb.get(c) or {"text": ""} for c in pred.chunk_ids]
        return {
            "answer": pred.answer,
            "steps": pred.steps,
            "queries": pred.queries,
            "chunk_ids": pred.chunk_ids,
            "evidences": evidences,
            "error": pred.error,
        }


class KbQaSUT:
    """被测执行器 = KB 自带的端到端 QA（WeKnora qa / LocalKB qa，评测线②）。"""

    kind = "kb-qa"

    def __init__(self, kb, model_cfg: ModelConfig | None = None):
        if kb is None:
            raise ValueError("kb-qa 需要 KB（--kb weknora 或 --kb local），不能为 none")
        self.kb = kb
        self.model_cfg = model_cfg or ModelConfig()

    def label(self) -> str:
        return f"{self.kb.name.upper()} KB-QA（{self.model_cfg.label()}）"

    def describe_line(self) -> str:
        extra = ""
        if hasattr(self.kb, "base_url"):
            extra = f" @ {self.kb.base_url} kb_id={self.kb.kb_id or '(server default)'}"
        return f"KB-QA（{self.kb.name}）{extra} · model={self.model_cfg.label()}"

    def answer(self, question: str) -> dict:
        from harness.textutil import net_retry

        out = net_retry(lambda: self.kb.qa(question))
        return {
            "answer": out["answer"],
            "steps": out.get("steps", 1),
            "queries": out.get("queries", [question]),
            "chunk_ids": out["chunk_ids"],
            "evidences": [{"text": t} for t in out.get("reference_texts", [])],
            "error": out.get("error", ""),
        }


def build_agent(
    name: str,
    kb,
    model_cfg: ModelConfig | None = None,
    top_k: int = 3,
    max_steps: int = 3,
    timeout: int = _HARNESS_TIMEOUT,
    use_mlflow: bool = True,
):
    """三轴组装入口：Agent × KB × Model → SUT 实例。"""
    model_cfg = model_cfg or ModelConfig()
    if name == "agentic-rag":
        return AgenticRagSUT(kb, model_cfg=model_cfg, top_k=top_k, max_steps=max_steps, use_mlflow=use_mlflow)
    if name == "kb-qa":
        return KbQaSUT(kb, model_cfg=model_cfg)
    if name in HARNESS_SLUGS:
        return HarnessCliSUT(name, model_cfg=model_cfg, timeout=timeout)
    raise KeyError(f"未知 agent: {name}（可选: {agent_choices()}）")
