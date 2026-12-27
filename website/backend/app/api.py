"""历史榜与题库只读 API，真实 Playground 及管理员 MLflow 查询。"""

import hashlib
import json

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from . import models, schemas
from .auth import require_admin, require_local_admin
from .db import get_db
from .services import harness_client as hc
from .services import mlflow_service as mf
from .verify_lm import active_config

router = APIRouter(prefix="/api/v1")

# 进程内响应缓存：key -> (etag, 序列化 body)。写接口调用 _invalidate() 全量失效。
_cache: dict[str, tuple[bytes, str]] = {}


def _invalidate() -> None:
    _cache.clear()


def _serve_cached(request: Request, key: str, build, *, cache=True) -> Response:
    hit = _cache.get(key) if cache else None
    if hit:
        body, etag = hit
    else:
        body = json.dumps(build(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        etag = '"' + hashlib.md5(body).hexdigest() + '"'
        if cache:
            _cache[key] = (body, etag)
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


def _content(db: Session, key: str) -> dict | list | None:
    row = db.get(models.Content, key)
    return row.data if row else None


def _public_entry(row):
    # Preserve field order for existing ETags. Only public submission fields belong here.
    return {
        "id": row.id, "model": row.model, "harness": row.harness, "type": row.type,
        "verified": row.verified, "status": row.status, "date": row.date,
        "evalset": f"{row.evalset_version} · 30题", "config": row.config, "overall": row.overall,
        "retrieval_hit": row.retrieval_hit, "by_difficulty": row.by_difficulty or {}, "by_type": row.by_type or {},
        "injection_rate": row.injection_rate, "refuse_rate": row.refuse_rate, "avg_steps": row.avg_steps, "note": row.note,
    }


@router.get("/leaderboard")
async def leaderboard(request: Request, db: Session = Depends(get_db)):
    def build() -> dict:
        meta = _content(db, "leaderboard_meta") or {}
        entries = (
            db.query(models.Submission)
            .filter(models.Submission.status == "verified", models.Submission.verified.is_(True))
            .order_by(models.Submission.overall.desc())
            .all()
        )
        return {
            "evalset_version": meta.get("evalset_version", "demo950"),
            "evalset_note": meta.get("evalset_note", ""),
            "updated_at": meta.get("updated_at", ""),
            "source": "db",
            "planned_roster": _content(db, "planned_roster") or {},
            "entries": [_public_entry(e) for e in entries],
        }

    return _serve_cached(request, "leaderboard", build, cache=False)


@router.get("/evalsets")
async def evalsets(request: Request, db: Session = Depends(get_db)):
    return _serve_cached(request, "evalsets", lambda: _content(db, "evalsets") or {})


@router.get("/playground/bank")
def playground_bank(db: Session = Depends(get_db)):
    """体验场题库：30 道基础知识选择题（demo950 托管集）。"""
    bank = _content(db, "question_bank") or []
    return {"count": len(bank), "items": [_question_fields(q) for q in bank]}


def _question_fields(q):
    return {field: q[field] for field in ("id", "level", "type", "domain", "q")}


def _question(db, question_id):
    bank = _content(db, "question_bank") or []
    q = next((item for item in bank if item["id"] == question_id), None)
    if not q:
        raise HTTPException(status_code=404, detail="question not found in bank")
    return q


@router.post("/playground/chat")
def playground_chat(body: schemas.ChatIn, db: Session = Depends(get_db)):
    """体验场使用当前裁判模型与已安装 CLI 流式作答。"""
    question_text = _question(db, body.question_id)["q"] if body.question_id else body.question.strip()
    if not body.question_id and not question_text:
        raise HTTPException(status_code=422, detail="question_id 或 question 必填其一")
    if body.harness not in hc.HARNESS_CLI:
        raise HTTPException(status_code=422, detail="请选择已支持的 Harness CLI")
    gateway = active_config(db)
    options = hc.probe_all(gateway=gateway)
    if not options["models"]:
        raise HTTPException(status_code=503, detail="裁判模型不可用，请检查后台配置后重新检测")
    if body.model != gateway.model:
        raise HTTPException(status_code=409, detail="裁判模型已变更，请重新检测")
    if body.harness not in options["harnesses"]:
        raise HTTPException(status_code=422, detail="该 CLI 未安装，请重新检测")

    def gen():
        try:
            for ev in hc.stream_answer(body.harness, question_text, gateway=gateway):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'text': str(e)[:200]}, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.get("/playground/probe")
def playground_probe(force: int = 0, db: Session = Depends(get_db)):
    """可达性探测矩阵：Model API / Harness CLI / 组合。force=1 跳过缓存。"""
    return hc.probe_all(force=bool(force), gateway=active_config(db))


@router.get("/faq")
async def faq(request: Request, db: Session = Depends(get_db)):
    def build() -> dict:
        rows = db.query(models.Faq).order_by(models.Faq.sort).all()
        # Replace only obsolete seed text on existing sites. Keep custom FAQs and the database untouched.
        seed = Path(__file__).resolve().parents[1] / "seed_data/faq.json"
        defaults = json.loads(seed.read_text(encoding="utf-8"))["faqs"]
        replacements = {(item["q"], item["previous_answer_sha256"]): item["a"]
                        for item in defaults if "previous_answer_sha256" in item}
        return {"faqs": [{"q": r.question,
                          "a": replacements.get((r.question, hashlib.sha256(r.answer.encode()).hexdigest()), r.answer)}
                         for r in rows]}

    return _serve_cached(request, "faq", build)


@router.get("/changelog")
async def changelog(request: Request, db: Session = Depends(get_db)):
    def build() -> dict:
        rows = db.query(models.ChangelogEntry).order_by(models.ChangelogEntry.id)
        return {"entries": [{"date": r.date, "tag": r.tag, "title": r.title, "items": r.items or []} for r in rows]}

    return _serve_cached(request, "changelog", build)


@router.get("/healthz")
def healthz():
    return {"ok": True}


@router.get("/mlflow/info", dependencies=[Depends(require_admin)])
def mlflow_info():
    """MLflow 入口信息：UI 地址 / 跟踪库 / 实验（前端 MLflow 入口使用）。"""
    details = mf.info()
    return {key: details[key] for key in ("ui_url", "evaluation_ui_url", "experiment")}


@router.get("/mlflow/runs", dependencies=[Depends(require_admin)])
def mlflow_runs(limit: int = 20):
    """最近提交 run 列表（每次提交 = 一次 run，含逐题 <Q, ANS> + 裁决 artifact）。"""
    try:
        return {"runs": mf.list_runs(limit), **mlflow_info()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"MLflow 不可用: {exc}") from exc


@router.get("/admin/submissions")
def admin_list_submissions(
    status: str = "pending",
    db: Session = Depends(get_db),
    _admin: models.AdminAccount = Depends(require_local_admin),
):
    """管理员只读查询历史直报（pending=待核实 / verified=已放行 / rejected=已拒绝 / all）。"""
    q = db.query(models.Submission).filter(
        ~db.query(models.EvaluationSubmission).filter(models.EvaluationSubmission.id == models.Submission.id).exists()
    ).order_by(models.Submission.overall.desc())
    if status != "all":
        q = q.filter(models.Submission.status == status)
    fields = ("id", "model", "harness", "evalset_version", "overall", "retrieval_hit", "injection_rate",
              "refuse_rate", "avg_steps", "date", "note", "config", "verified", "status")
    items = [{field: getattr(entry, field) for field in fields} for entry in q]
    return {"status": status, "count": len(items), "items": items}
