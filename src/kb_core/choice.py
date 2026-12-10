"""Objective response parsing shared by Pi and the server Verifier."""

import re
import unicodedata


def parse_choices(text, task):
    if isinstance(text, list) and all(isinstance(item, str) and re.fullmatch("[A-Z]", item) for item in text):
        text = ", ".join(text)
    if not isinstance(text, str):
        return None
    normalized = unicodedata.normalize("NFKC", text).strip().upper()
    match = re.fullmatch(r"(?:FINAL\s*:\s*)?([A-Z](?:[\s,、]*[A-Z])*)[.。]?", normalized)
    if not match:
        return None
    selected = re.findall("[A-Z]", match.group(1))
    options = task["options"]
    allowed = set(options) if isinstance(options, dict) else {option["label"] for option in options}
    if (not set(selected) <= allowed or len(selected) != len(set(selected))
            or (task["format"] == "single" and len(selected) != 1)):
        return None
    return sorted(selected)
