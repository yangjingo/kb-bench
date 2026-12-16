"""全部 API 路由：GET 与现有静态 JSON 契约同构；写接口用静态 Token 鉴权。

性能：GET 走进程内响应缓存（写操作即失效）+ ETag/304 条件请求，轮询近乎零成本。
"""

import hashlib
import json
import random
import secrets

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from src.kb_core.llm_judge import JudgeConfig, JudgeUnavailable, judge

from . import models, schemas
from .auth import require_admin, require_local_admin, secret_digest
from .db import get_db
from .evaluation_auth import legacy_token
from .services import harness_client as hc
from .services import llm
from .services import mlflow_service as mf
from .submission_quota import consume_submission_slot
from .verify_lm import active_config, online_config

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


def require_token(request: Request, x_api_token: str = Header(default="")) -> str:
    expected = legacy_token(request)
    if not expected or not secrets.compare_digest(x_api_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid or missing X-Api-Token")
    return secret_digest(x_api_token)


# ---------- 读接口（与旧静态 JSON 同构） ----------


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


def _question_view(q):
    return {**_question_fields(q), "ref": q["ref"], "evidence": q["evidence_text"]}


def _question(db, question_id):
    bank = _content(db, "question_bank") or []
    q = next((item for item in bank if item["id"] == question_id), None)
    if not q:
        raise HTTPException(status_code=404, detail="question not found in bank")
    return q


def _required_bank(db):
    bank = _content(db, "question_bank") or []
    if not bank:
        raise HTTPException(status_code=503, detail="题库未导入，请运行 seed.py")
    return bank


def _judge_answer(config, question, text):
    task = {"question": question["q"], "options": question.get("options", []),
            "format": question.get("format")}
    golden = {"answer": question.get("answer_labels") or question["ref"]}
    rules = {"kind": "set_match" if task["format"] == "multi" else "exact_match"}
    try:
        result = judge(config, task, text, golden, rules)
    except JudgeUnavailable as error:
        return None, str(error)
    return result["pass"], result["judge_version"]


def _batch_answers(questions, models, gateway):
    with ThreadPoolExecutor(max_workers=15) as pool:
        calls = {(q["id"], key): pool.submit(llm.answer, key, "PI", q["q"], q["evidence_text"], gateway=gateway)
                 for q in questions for key in models}
        return {key: call.result() for key, call in calls.items()}


@router.post("/playground/sample")
def playground_sample(body: schemas.SampleIn, db: Session = Depends(get_db)):
    """从题库真实随机抽 n 题 → 双真实模型并行作答 → 按站点配置判定。"""
    bank = _required_bank(db)
    picked = random.sample(bank, min(body.n, len(bank)))
    gateway = online_config(db)
    judge_config = gateway or JudgeConfig.from_env()
    labels = {key: model["label"] for key, model in llm.MODELS.items()}
    results = _batch_answers(picked, labels, gateway)
    items = []
    for q in picked:
        answers = {}
        for key in labels:
            result = results[q["id"], key]
            latency = result["latency_s"]
            if result.get("error"):
                answers[key] = {"text": f"调用失败：{result['error']}", "pass": False, "judge": "error",
                                "latency_s": latency, "error": True}
            else:
                passed, how = _judge_answer(judge_config, q, result["text"])
                answers[key] = {"text": result["text"], "pass": passed, "judge": how,
                                "latency_s": latency, "usage": result.get("usage") or {}}
        items.append({**_question_view(q), "answers": answers})

    stats = {}
    for key in labels:
        valid = [item["answers"][key] for item in items if not item["answers"][key].get("error")]
        passes = [answer["pass"] for answer in valid]
        stats[key] = {
            "pass": None if None in passes else f"{sum(map(bool, passes))}/{len(items)}",
            "tokens": sum(answer["usage"].get("total_tokens", 0) for answer in valid),
            "avg_latency_s": round(sum(answer["latency_s"] for answer in valid) / len(items), 2),
        }
    return {"count": len(items), "summary": {key: stat["pass"] for key, stat in stats.items()},
            "stats": stats, "model_labels": labels, "items": items}


@router.post("/playground/answer")
def playground_answer(body: schemas.AnswerIn, db: Session = Depends(get_db)):
    """Model × Harness 组合作答：真实模型 + Harness 风格预设（待真实框架接入后替换）。"""
    q = _question(db, body.question_id)
    if body.harness not in llm.HARNESS_PRESETS:
        raise HTTPException(status_code=422, detail=f"harness must be one of {list(llm.HARNESS_PRESETS)}")
    if body.model not in llm.MODELS:
        raise HTTPException(status_code=422, detail=f"model must be one of {list(llm.MODELS)}")
    if not llm.MODELS[body.model].get("enabled"):
        raise HTTPException(status_code=422, detail=f"模型未接入/未上架：{body.model}")
    gateway = online_config(db)
    r = llm.answer(body.model, body.harness, q["q"], q["evidence_text"], gateway=gateway)
    if r.get("error"):
        passed, how = False, "error"
    else:
        passed, how = _judge_answer(gateway or JudgeConfig.from_env(), q, r["text"])
    return {
        "question": _question_view(q),
        "model": body.model,
        "model_label": llm.MODELS[body.model]["label"],
        "harness": body.harness,
        "text": r["text"],
        "latency_s": r["latency_s"],
        "usage": r.get("usage"),
        "error": r.get("error"),
        "pass": passed,
        "judge": how,
    }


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


@router.post("/playground/arena")
def playground_arena(db: Session = Depends(get_db)):
    """竞技场盲测：题库随机 1 题，双真实模型匿名作答（A/B 随机槽位），投票后由前端揭晓。"""
    q = random.choice(_required_bank(db))
    gateway = online_config(db)
    judge_config = gateway or JudgeConfig.from_env()
    pair = llm.enabled_models()[:2]
    answers = _batch_answers([q], pair, gateway)
    a_mk, b_mk = pair if random.random() < 0.5 else reversed(pair)

    def pack(model_key: str) -> dict:
        r = answers[q["id"], model_key]
        if r.get("error"):
            return {"combo": model_key, "text": f"调用失败：{r['error']}", "latency_s": r["latency_s"], "pass": False, "judge": "error", "usage": None, "error": True}
        passed, how = _judge_answer(judge_config, q, r["text"])
        return {"combo": model_key, "text": r["text"], "latency_s": r["latency_s"], "pass": passed, "judge": how, "usage": r.get("usage")}

    return {
        "question": {"id": q["id"], "level": q["level"], "type": q["type"], "q": q["q"], "ref": q["ref"]},
        "a": pack(a_mk),
        "b": pack(b_mk),
    }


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


# ---------- 写接口 ----------


@router.get("/playground/votes")
def vote_tally(question_id: str, combo_a: str, combo_b: str, db: Session = Depends(get_db)):
    rows = (
        db.query(models.Vote)
        .filter(
            models.Vote.question_id == question_id,
            models.Vote.combo_a.in_([combo_a, combo_b]),
            models.Vote.combo_b.in_([combo_a, combo_b]),
        )
        .all()
    )
    tally = {"a": 0, "b": 0, "tie": 0, "bad": 0}
    for v in rows:
        # 归一：vote 存的是「投给 combo_a 槽位」，槽位顺序按提交时的 A/B；
        # 查询时 A/B 可能对调，故按 vote 记录的 slot 语义对齐
        slot = v.vote
        if v.combo_a != combo_a and slot in ("a", "b"):
            slot = "b" if slot == "a" else "a"
        tally[slot] += 1
    return tally


@router.post("/playground/votes")
def vote(body: schemas.VoteIn, db: Session = Depends(get_db)):
    if body.vote not in ("a", "b", "tie", "bad"):
        raise HTTPException(status_code=422, detail="vote must be a|b|tie|bad")
    db.add(models.Vote(question_id=body.question_id, combo_a=body.combo_a, combo_b=body.combo_b, vote=body.vote))
    db.commit()
    _invalidate()
    return {"ok": True}


@router.post("/submissions", status_code=201)
def submit(
    body: schemas.SubmissionIn,
    db: Session = Depends(get_db),
    token_digest: str = Depends(require_token),
):
    from .services.aggregation import aggregate_results

    if body.verified:
        raise HTTPException(status_code=403, detail="请使用管理员审核流程")
    agg = aggregate_results(body, verified=False)
    sub_id = f"direct_{uuid4().hex}"
    consume_submission_slot(db, token_digest)

    db.add(models.Submission(id=sub_id, **agg["fields"]))
    db.commit()
    _invalidate()
    return {"id": sub_id, "mlflow_run_id": None,
            **agg["summary"], "status": "created",
            "submission_status": agg["fields"]["status"], "verified": agg["fields"]["verified"]}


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


@router.post("/questions/bulk")
def upload_questions(
    body: schemas.QuestionsBulkIn,
    db: Session = Depends(get_db),
    _token: str = Depends(require_token),
):
    """数据集 CLI 上传原始题目 → 体验场题库（Content.question_bank，按 id 合并）。"""
    row = db.get(models.Content, "question_bank")
    bank = row.data if row and row.data and body.mode != "replace" else []
    by_id = {q.get("id"): q for q in bank if isinstance(q, dict)}
    by_id.update((q.id, q.model_dump()) for q in body.questions)
    bank = list(by_id.values())
    if row:
        row.data = bank
    else:
        db.add(models.Content(key="question_bank", data=bank))
    db.commit()
    return {"ok": True, "bank_size": len(bank), "imported": len(body.questions), "mode": body.mode}


# ---------- 管理员核实：pending 提交 → 真实榜单 ----------


@router.get("/admin/submissions")
def admin_list_submissions(
    status: str = "pending",
    db: Session = Depends(get_db),
    _admin: models.AdminAccount = Depends(require_local_admin),
):
    """管理员：按状态列出提交（pending=待核实 / verified=已放行 / rejected=已拒绝 / all）。"""
    q = db.query(models.Submission).filter(
        ~db.query(models.EvaluationSubmission).filter(models.EvaluationSubmission.id == models.Submission.id).exists()
    ).order_by(models.Submission.overall.desc())
    if status != "all":
        q = q.filter(models.Submission.status == status)
    fields = ("id", "model", "harness", "evalset_version", "overall", "retrieval_hit", "injection_rate",
              "refuse_rate", "avg_steps", "date", "note", "config", "verified", "status")
    items = [{field: getattr(entry, field) for field in fields} for entry in q]
    return {"status": status, "count": len(items), "items": items}


def _review_direct(db, admin, submission_id, status):
    row = db.get(models.Submission, submission_id)
    if not row or db.get(models.EvaluationSubmission, submission_id):
        raise HTTPException(status_code=404, detail="submission not found")
    row.verified = status == "verified"
    row.status = status
    db.add(models.EvaluationAuditEvent(resource_id=row.id, tenant=admin.tenant, actor=f"admin:{admin.username}",
                                       action=f"submission.legacy_{status}"))
    db.commit()
    _invalidate()
    return {"ok": True, "id": row.id, "status": row.status}


@router.post("/admin/submissions/{submission_id}/verify")
def admin_verify_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    _admin: models.AdminAccount = Depends(require_local_admin),
):
    """管理员核实通过 → 进入真实榜单。"""
    return _review_direct(db, _admin, submission_id, "verified")


@router.post("/admin/submissions/{submission_id}/reject")
def admin_reject_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    _admin: models.AdminAccount = Depends(require_local_admin),
):
    """管理员拒绝（保留记录可追溯，不进榜单）。"""
    return _review_direct(db, _admin, submission_id, "rejected")


@router.delete("/submissions/{submission_id}")
def delete_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    _admin: models.AdminAccount = Depends(require_local_admin),
):
    """从榜单下架直报成绩并保留审核历史。"""
    _review_direct(db, _admin, submission_id, "rejected")
    return {"ok": True, "id": submission_id}
