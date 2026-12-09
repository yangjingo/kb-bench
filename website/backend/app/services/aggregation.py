"""提交结果 → 榜单字段的服务端重算（不信任客户端汇总值）。"""

from .. import schemas


def aggregate_results(body: schemas.SubmissionIn, verified: bool = False) -> dict:
    results = body.results
    if results:
        total = len(results)
        passed = sum(1 for r in results if r.pass_)
        hits = sum(1 for r in results if r.retrieval_hit)
        overall = round(passed / total, 4)
        retrieval_hit = round(hits / total, 4)

        by_difficulty: dict[str, dict] = {}
        by_type: dict[str, dict] = {}
        for r in results:
            for bucket, key in ((by_difficulty, r.difficulty), (by_type, r.question_type)):
                if not key:
                    continue
                b = bucket.setdefault(key, {"pass": 0, "n": 0})
                b["n"] += 1
                b["pass"] += 1 if r.pass_ else 0
        by_difficulty = {k: round(v["pass"] / v["n"], 3) for k, v in by_difficulty.items()}
        by_type = {k: round(v["pass"] / v["n"], 3) for k, v in by_type.items()}
    else:  # 允许直接提交汇总值（如第三方框架无法导出逐题结果时）
        total = passed = 0
        overall = 0.0
        retrieval_hit = 0.0
        by_difficulty, by_type = dict(body.by_difficulty), dict(body.by_type)

    fields = {
        "model": body.model,
        "harness": body.harness,
        "type": "real",
        "evalset_version": body.evalset_version,
        "config": body.config,
        "overall": overall,
        "retrieval_hit": retrieval_hit,
        "by_difficulty": by_difficulty,
        "by_type": by_type,
        "injection_rate": body.injection_rate,
        "refuse_rate": body.refuse_rate,
        "avg_steps": body.avg_steps,
        "date": body.date,
        "note": body.note,
        # 外部提交默认 pending，管理员核实（admin verify）后才进真实榜单；
        # verified=True 仅用于管理员/可信通道直达
        "verified": verified,
        "status": "verified" if verified else "pending",
    }
    return {"fields": fields, "summary": {"overall": overall, "retrieval_hit": retrieval_hit, "total": total, "passed": passed}}
