"""导入 website/data/*.json（已迁移至 seed_data/）→ SQLite。可重复执行（覆盖式）。"""

import json
import os

from app.db import Base, SessionLocal, engine
from app import models

SEED = os.path.join(os.path.dirname(__file__), "seed_data")


def load(name: str):
    with open(os.path.join(SEED, name), encoding="utf-8") as f:
        return json.load(f)


def load_bank() -> list:
    """demo950 托管数据集 → 体验场题库（30 道基础知识选择题，ACCEPTED 过滤）。"""
    import json as _json

    path = os.path.join(SEED, "evalset_demo950.jsonl")
    bank = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = _json.loads(line)
            if r.get("status") not in (None, "ACCEPTED"):
                continue
            ev = r.get("evidence") or []
            evidence_text = "\n".join(
                f"[§{e.get('section', '')}] {e.get('verbatim', '')}" for e in ev if isinstance(e, dict)
            )
            bank.append({
                "id": r["id"],
                "level": r.get("difficulty", "L1"),
                "type": r.get("question_type", "fact"),
                "format": r.get("format", ""),
                "domain": r.get("sub_domain", ""),
                "q": r["question"],
                "options": r.get("options") or [],
                "answer_labels": r.get("answer_labels") or [],
                "explanation": r.get("explanation", ""),
                "ref": r["answer"],
                "metric": r.get("metric", ""),
                "evidence_text": evidence_text or r["answer"],
            })
    return bank


def main() -> None:
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        lb = load("leaderboard.json")
        db.merge(models.Content(key="leaderboard_meta", data={
            "evalset_version": lb["evalset_version"],
            "evalset_note": lb.get("evalset_note", ""),
            "updated_at": lb["updated_at"],
        }))
        db.merge(models.Content(key="planned_roster", data=lb.get("planned_roster", {})))
        for e in lb["entries"]:
            db.merge(models.Submission(
                id=e["id"], model=e["model"], harness=e["harness"], type=e["type"],
                evalset_version=lb["evalset_version"], config=e.get("config", ""),
                overall=e["overall"], retrieval_hit=e.get("retrieval_hit", 0.0),
                by_difficulty=e.get("by_difficulty", {}), by_type=e.get("by_type", {}),
                injection_rate=e.get("injection_rate", 0.0), refuse_rate=e.get("refuse_rate", 0.0),
                avg_steps=e.get("avg_steps", 0.0), date=e.get("date", ""),
                note=e.get("note", ""), verified=e.get("verified", False),
                status="verified" if e.get("verified") else "mock",
            ))

        db.merge(models.Content(key="evalsets", data=load("evalsets.json")))
        db.merge(models.Content(key="question_bank", data=load_bank()))
        # MOCK 演示条目全量下线（真实提交经 API/评测脚本入库）
        db.query(models.Submission).filter(models.Submission.type == "mock").delete()

        db.query(models.Faq).delete()
        for i, f in enumerate(load("faq.json")["faqs"]):
            db.add(models.Faq(question=f["q"], answer=f["a"], sort=i))

        db.query(models.ChangelogEntry).delete()
        for c in load("changelog.json")["entries"]:
            db.add(models.ChangelogEntry(date=c["date"], tag=c["tag"], title=c["title"], items=c["items"]))

        db.commit()
        bank_n = len(db.query(models.Content).filter(models.Content.key == "question_bank").first().data or []) if db.query(models.Content).filter(models.Content.key == "question_bank").first() else 0
        print("seeded: submissions=%d faqs=%d changelog=%d bank=%d" % (
            db.query(models.Submission).count(),
            db.query(models.Faq).count(),
            db.query(models.ChangelogEntry).count(),
            bank_n,
        ))
    finally:
        db.close()


if __name__ == "__main__":
    main()
