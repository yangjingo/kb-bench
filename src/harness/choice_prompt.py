"""Deterministic parsing and scoring for Demo950 choice answers."""

def choice_prompt(task):
    choices = task["options"]
    entries = choices.items() if isinstance(choices, dict) else ((item["label"], item["text"]) for item in choices)
    options = "\n".join(f"{label}. {text}" for label, text in entries)
    mode = "选择一个选项" if task["format"] == "single" else "选择所有正确选项，用逗号分隔"
    return (
        "回答以下中文基础知识选择题。只使用你已有的知识，不调用工具、不读取文件、不检索网络。\n"
        f"{mode}。只输出一行，格式为 FINAL: 后跟选项字母。不要写解释。\n\n"
        f"{task['question']}\n{options}"
    )
