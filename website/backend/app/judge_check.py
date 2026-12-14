"""Send two synthetic answers through the configured online Judge."""

from src.kb_core.llm_judge import JudgeConfig, JudgeUnavailable, judge


def main():
    config = JudgeConfig.from_env()
    if config.api_key.strip() in {"", "xxxxxxx"}:
        raise SystemExit("请配置 VERIFY_LM_API_KEY")

    task = {"question": "2 + 2 等于几？", "format": "single", "options": {"A": "4", "B": "5"}}
    for answer, expected in [("我的答案是 A，结果是 4。", True), ("我的答案是 B，结果是 5。", False)]:
        try:
            result = judge(config, task, answer, {"answer": ["A"]}, {"kind": "exact_match"})
        except JudgeUnavailable as exc:
            raise SystemExit(f"Verify Judge 调用失败：{exc}") from None
        if result["pass"] is not expected:
            raise SystemExit("Verify Judge 返回了意外判定")
    print(f"Verify Judge OK ({config.model}): 1 correct, 1 incorrect")


if __name__ == "__main__":
    main()
