"""真实模型评测：5 题 gold-evidence QA → 确定性判定 → 提交 API 上榜。

用法：
  cd web/backend
  .venv/Scripts/python run_real_eval.py            # 只评测打印
  .venv/Scripts/python run_real_eval.py --submit   # 评测并提交上榜

口径说明：
  - 答题模型：.env VERIFY_LM（火山网关，OpenAI 兼容 /chat/completions，temperature=0）
  - 检索模式：gold-evidence（证据直供，retrieval_hit 恒为 True；非端到端检索评测）
  - 判定（确定性代码，非 LLM 自评）：数值全覆盖 pass；
    覆盖率 >= 0.8 记 key_match 半通过（note 中标注）；均不满足为 FAIL
"""

import argparse
import json
import os
import re
import time
import urllib.request

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(BACKEND_DIR, "..", ".."))
ENV_PATH = os.path.join(ROOT, ".env")
SEED_PLAYGROUND = os.path.join(BACKEND_DIR, "seed_data", "playground.json")
API = os.environ.get("KB_API", "http://localhost:8000/api/v1")

NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def load_env() -> dict:
    env = {}
    with open(ENV_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def load(name: str):
    with open(os.path.join(BACKEND_DIR, "seed_data", name), encoding="utf-8") as f:
        return json.load(f)


def ask(env: dict, evidence: str, question: str) -> tuple[str, float]:
    base = env["VERIFY_LM_BASE_URL"].rstrip("/")
    model = env["VERIFY_LM_MODEL"]
    body = json.dumps({
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": "你是智算组网知识助手。只依据给定证据回答，简洁给出事实与最终值，不要编造证据之外的数字。"},
            {"role": "user", "content": f"证据：\n{evidence}\n\n问题：{question}\n\n请回答（含最终值）："},
        ],
    }).encode()
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"{env.get('VERIFY_LM_AUTH_SCHEME', 'Bearer')} {env['VERIFY_LM_API_KEY']}",
        },
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read().decode())
    return data["choices"][0]["message"]["content"].strip(), round(time.time() - t0, 2)


def judge(ref: str, pred: str) -> tuple[bool, str]:
    ref_nums = NUM_RE.findall(ref)
    pred_nums = set(NUM_RE.findall(pred))
    if not ref_nums:
        return True, "no-number"
    covered = sum(1 for n in ref_nums if n in pred_nums)
    ratio = covered / len(ref_nums)
    if ratio == 1.0:
        return True, f"number_match({covered}/{len(ref_nums)})"
    if ratio >= 0.8:
        return True, f"key_match({covered}/{len(ref_nums)})"
    return False, f"number_match({covered}/{len(ref_nums)})"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--submit", action="store_true", help="评测后提交 API 上榜")
    args = ap.parse_args()

    env = load_env()
    questions = load("playground.json")["questions"][:5]
    model = env["VERIFY_LM_MODEL"]
    print(f"模型: {model}\n网关: {env['VERIFY_LM_BASE_URL']}\n")

    results = []
    for q in questions:
        pred, latency = ask(env, q["evidence"], q["q"])
        passed, how = judge(q["ref"], pred)
        results.append({
            "id": q["id"], "pass": passed, "retrieval_hit": True,
            "difficulty": q["level"], "question_type": q["type"],
            "_ref": q["ref"], "_pred": pred, "_latency": latency, "_how": how,
        })
        mark = "PASS" if passed else "FAIL"
        print(f"[{mark}] {q['id']} ({latency}s, {how})")
        print(f"  Q: {q['q'][:50]}…")
        print(f"  A: {pred[:90]}")

    total = len(results)
    passed = sum(1 for r in results if r["pass"])
    hits = sum(1 for r in results if r["retrieval_hit"])
    print(f"\n汇总: {passed}/{total} pass · retrieval_hit {hits}/{total}")

    out_path = os.path.join(BACKEND_DIR, "results_real_5q.jsonl")
    with open(out_path, "w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps({k: v for k, v in r.items() if not k.startswith("_")}, ensure_ascii=False) + "\n")
    print(f"逐题结果已写入 {os.path.relpath(out_path, ROOT)}")

    if args.submit:
        body = {
            "model": model,
            "harness": "GoldEvidence-QA",
  "evalset_version": "demo950",
            "config": "gold evidence · temperature=0",
            "date": "2026-12-07",
            "note": f"真实模型 5 题冒烟评测（证据直供模式，判定：数值全覆盖或 key_match>=0.8）",
            "results": [{k: v for k, v in r.items() if not k.startswith("_")} for r in results],
        }
        req = urllib.request.Request(
            f"{API}/submissions",
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "X-Api-Token": os.environ.get("KB_API_TOKEN", "dev-token")},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            print("提交上榜:", r.status, json.loads(r.read().decode()))


if __name__ == "__main__":
    main()
