"""全部 API 路由：GET 与现有静态 JSON 契约同构；写接口用静态 Token 鉴权。

性能：GET 走进程内响应缓存（写操作即失效）+ ETag/304 条件请求，轮询近乎零成本。
"""

import hashlib
import json
import random
import secrets

from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from . import models, schemas
from .auth import require_admin, require_local_admin, secret_digest
from .db import get_db
from .evaluation_auth import legacy_token
from .services import harness_client as hc
from .services import llm
from .services import mlflow_service as mf
from .submission_quota import consume_submission_slot

router = APIRouter(prefix="/api/v1")

# 进程内响应缓存：key -> (etag, 序列化 body)。写接口调用 _invalidate() 全量失效。
_cache: dict[str, tuple[str, str]] = {}


def _invalidate() -> None:
    _cache.clear()


def _serve_cached(request: Request, key: str, build, *, cache=True) -> Response:
    hit = _cache.get(key) if cache else None
    if hit:
        body, etag = hit
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
        return Response(content=body, media_type="application/json", headers={"ETag": etag, "Cache-Control": "no-cache"})
    data = build()
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    etag = '"' + hashlib.md5(body.encode("utf-8")).hexdigest() + '"'
    if cache:
        _cache[key] = (body, etag)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
    return Response(content=body, media_type="application/json", headers={"ETag": etag, "Cache-Control": "no-cache"})


def _content(db: Session, key: str) -> dict | list | None:
    row = db.get(models.Content, key)
    return row.data if row else None


def require_token(request: Request, x_api_token: str = Header(default="")) -> str:
    expected = legacy_token(request)
    if not expected or not secrets.compare_digest(x_api_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid or missing X-Api-Token")
    return secret_digest(x_api_token)


# ---------- 读接口（与旧静态 JSON 同构） ----------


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
            "entries": [
                {
                    "id": e.id,
                    "model": e.model,
                    "harness": e.harness,
                    "type": e.type,
                    "verified": e.verified,
                    "status": e.status,
                    "date": e.date,
                    "evalset": f"{e.evalset_version} · 30题",
                    "config": e.config,
                    "overall": e.overall,
                    "retrieval_hit": e.retrieval_hit,
                    "by_difficulty": e.by_difficulty or {},
                    "by_type": e.by_type or {},
                    "injection_rate": e.injection_rate,
                    "refuse_rate": e.refuse_rate,
                    "avg_steps": e.avg_steps,
                    "note": e.note,
                }
                for e in entries
            ],
        }

    return _serve_cached(request, "leaderboard", build, cache=False)


@router.get("/evalsets")
async def evalsets(request: Request, db: Session = Depends(get_db)):
    return _serve_cached(request, "evalsets", lambda: _content(db, "evalsets") or {})


@router.get("/playground/bank")
def playground_bank(db: Session = Depends(get_db)):
    """体验场题库：30 道基础知识选择题（demo950 托管集）。"""
    bank = _content(db, "question_bank") or []
    return {
        "count": len(bank),
        "items": [
            {"id": b["id"], "level": b["level"], "type": b["type"], "domain": b["domain"], "q": b["q"]}
            for b in bank
        ],
    }


@router.post("/playground/sample")
def playground_sample(body: schemas.SampleIn, db: Session = Depends(get_db)):
    """从题库真实随机抽 n 题 → 双真实模型并行作答 → 确定性判定。"""
    bank = _content(db, "question_bank") or []
    if not bank:
        raise HTTPException(status_code=503, detail="题库未导入，请运行 seed.py")
    picked = random.sample(bank, min(body.n, len(bank)))

    def run(q: dict, model_key: str):
        return model_key, llm.answer(model_key, "PI", q["q"], q["evidence_text"])

    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=15) as ex:
        model_keys = list(llm.MODELS.keys())
        pending = {q["id"]: {mk: ex.submit(run, q, mk) for mk in model_keys} for q in picked}
        for qid, mk_futs in pending.items():
            for mk, fut in mk_futs.items():
                _, r = fut.result()
                results.setdefault(qid, {})[mk] = r

    items = []
    per_model_pass = {mk: 0 for mk in model_keys}
    per_model_tokens = {mk: 0 for mk in model_keys}
    per_model_latency = {mk: 0.0 for mk in model_keys}
    for q in picked:
        entry_answers = {}
        for mk in model_keys:
            r = results[q["id"]][mk]
            if r.get("error"):
                entry_answers[mk] = {"text": f"调用失败：{r['error']}", "pass": False, "judge": "error", "latency_s": r["latency_s"], "error": True}
                continue
            passed, how = llm.judge(q["ref"], r["text"])
            per_model_pass[mk] += 1 if passed else 0
            usage = r.get("usage") or {}
            per_model_tokens[mk] += usage.get("total_tokens", 0)
            per_model_latency[mk] += r["latency_s"]
            entry_answers[mk] = {"text": r["text"], "pass": passed, "judge": how, "latency_s": r["latency_s"], "usage": usage}
        items.append({
            "id": q["id"], "level": q["level"], "type": q["type"], "domain": q["domain"],
            "q": q["q"], "ref": q["ref"], "evidence": q["evidence_text"],
            "answers": entry_answers,
        })
    return {
        "count": len(items),
        "summary": {mk: f"{p}/{len(items)}" for mk, p in per_model_pass.items()},
        "stats": {
            mk: {
                "pass": f"{per_model_pass[mk]}/{len(items)}",
                "tokens": per_model_tokens[mk],
                "avg_latency_s": round(per_model_latency[mk] / len(items), 2),
            }
            for mk in model_keys
        },
        "model_labels": {mk: llm.MODELS[mk]["label"] for mk in model_keys},
        "items": items,
    }


@router.post("/playground/answer")
def playground_answer(body: schemas.AnswerIn, db: Session = Depends(get_db)):
    """Model × Harness 组合作答：真实模型 + Harness 风格预设（待真实框架接入后替换）。"""
    bank = _content(db, "question_bank") or []
    q = next((b for b in bank if b["id"] == body.question_id), None)
    if not q:
        raise HTTPException(status_code=404, detail="question not found in bank")
    if body.harness not in llm.HARNESS_PRESETS:
        raise HTTPException(status_code=422, detail=f"harness must be one of {list(llm.HARNESS_PRESETS)}")
    if body.model not in llm.MODELS:
        raise HTTPException(status_code=422, detail=f"model must be one of {list(llm.MODELS)}")
    if not llm.MODELS[body.model].get("enabled"):
        raise HTTPException(status_code=422, detail=f"模型未接入/未上架：{body.model}")
    r = llm.answer(body.model, body.harness, q["q"], q["evidence_text"])
    if r.get("error"):
        passed, how = False, "error"
    else:
        passed, how = llm.judge(q["ref"], r["text"])
    return {
        "question": {
            "id": q["id"], "level": q["level"], "type": q["type"],
            "domain": q["domain"], "q": q["q"], "ref": q["ref"], "evidence": q["evidence_text"],
        },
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
    """Chatbot 式流式对话：题库选题=证据直供；自由输入=通用知识模式。"""
    question_text = ""
    evidence_text = ""
    ref = ""
    if body.question_id:
        bank = _content(db, "question_bank") or []
        q = next((b for b in bank if b["id"] == body.question_id), None)
        if not q:
            raise HTTPException(status_code=404, detail="question not found in bank")
        question_text = q["q"]
        evidence_text = q["evidence_text"]
        ref = q["ref"]
    else:
        question_text = body.question.strip()
        if not question_text:
            raise HTTPException(status_code=422, detail="question_id 或 question 必填其一")
    if body.harness not in llm.HARNESS_PRESETS:
        raise HTTPException(status_code=422, detail=f"harness must be one of {list(llm.HARNESS_PRESETS)}")
    if body.model not in llm.MODELS:
        raise HTTPException(status_code=422, detail=f"model must be one of {list(llm.MODELS)}")

    def gen():
        try:
            for ev in hc.stream_answer(body.model, body.harness, question_text, evidence_text):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'text': str(e)[:200]}, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.get("/playground/probe")
def playground_probe(force: int = 0):
    """可达性探测矩阵：Model API / Harness CLI / 组合。force=1 跳过缓存。"""
    return hc.probe_all(force=bool(force))


@router.post("/playground/arena")
def playground_arena(db: Session = Depends(get_db)):
    """竞技场盲测：题库随机 1 题，双真实模型匿名作答（A/B 随机槽位），投票后由前端揭晓。"""
    bank = _content(db, "question_bank") or []
    if not bank:
        raise HTTPException(status_code=503, detail="题库未导入，请运行 seed.py")
    q = random.choice(bank)

    def run(model_key: str):
        return model_key, llm.answer(model_key, "PI", q["q"], q["evidence_text"])

    enabled = llm.enabled_models()
    pair = [enabled[0], enabled[1]]  # 默认前两个已启用模型（DS41 FLASH / GLM5.3 FLASH）
    with ThreadPoolExecutor(max_workers=2) as ex:
        res = [f.result() for f in [ex.submit(run, mk) for mk in pair]]

    if random.random() < 0.5:
        a_mk, b_mk = pair[0], pair[1]
    else:
        a_mk, b_mk = pair[1], pair[0]

    def pack(model_key: str) -> dict:
        _, r = next(x for x in res if x[0] == model_key)
        if r.get("error"):
            return {"combo": model_key, "text": f"调用失败：{r['error']}", "latency_s": r["latency_s"], "pass": False, "judge": "error", "usage": None, "error": True}
        passed, how = llm.judge(q["ref"], r["text"])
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
        return {"faqs": [{"q": r.question, "a": r.answer} for r in rows]}

    return _serve_cached(request, "faq", build)


@router.get("/changelog")
async def changelog(request: Request, db: Session = Depends(get_db)):
    def build() -> dict:
        rows = db.query(models.ChangelogEntry).order_by(models.ChangelogEntry.id.desc()).all()
        return {
            "entries": [
                {"date": r.date, "tag": r.tag, "title": r.title, "items": r.items or []}
                for r in reversed(rows)
            ]
        }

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
    sub_id = f"{body.model}__{body.harness}".lower().replace(" ", "-").replace("/", "-")
    consume_submission_slot(db, token_digest)

    def _mlflow_log(status: str) -> dict | None:
        """每次提交 = 一次 MLflow run（<Q, ANS> + 裁决留档）；MLflow 故障不阻断提交。"""
        try:
            bank_row = db.get(models.Content, "question_bank")
            return mf.log_submission(
                sub_id=sub_id, model=body.model, harness=body.harness,
                evalset_version=body.evalset_version, config=body.config,
                note=body.note, status=status,
                overall=agg["summary"]["overall"],
                retrieval_hit=agg["summary"]["retrieval_hit"],
                results=body.results,
                bank=(bank_row.data if bank_row else []) or [],
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[mlflow] run 记录失败: {exc}")
            return None

    existing = db.get(models.Submission, sub_id)
    if existing:  # 同组合 24h 内可覆盖重提：直接覆盖
        for k, v in agg["fields"].items():
            setattr(existing, k, v)
        db.commit()
        _invalidate()
        run = _mlflow_log(existing.status)
        return {"id": sub_id, "mlflow_run_id": run["run_id"] if run else None,
                **agg["summary"], "status": "updated",
                "submission_status": existing.status, "verified": existing.verified}
    db.add(models.Submission(id=sub_id, **agg["fields"]))
    db.commit()
    _invalidate()
    run = _mlflow_log(agg["fields"]["status"])
    return {"id": sub_id, "mlflow_run_id": run["run_id"] if run else None,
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
    bank: list[dict] = list(row.data or []) if row else []
    if body.mode == "replace":
        bank = []
    by_id = {q.get("id"): q for q in bank if isinstance(q, dict)}
    for q in body.questions:
        item = q.model_dump()
        by_id[q.id] = item  # 同 id 覆盖（新版本题目修正）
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
    return {
        "status": status,
        "count": q.count(),
        "items": [
            {
                "id": e.id, "model": e.model, "harness": e.harness,
                "evalset_version": e.evalset_version, "overall": e.overall,
                "retrieval_hit": e.retrieval_hit, "injection_rate": e.injection_rate,
                "refuse_rate": e.refuse_rate, "avg_steps": e.avg_steps,
                "date": e.date, "note": e.note, "config": e.config,
                "verified": e.verified, "status": e.status,
            }
            for e in q.all()
        ],
    }


@router.post("/admin/submissions/{submission_id}/verify")
def admin_verify_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    _admin: models.AdminAccount = Depends(require_local_admin),
):
    """管理员核实通过 → 进入真实榜单。"""
    row = db.get(models.Submission, submission_id)
    if not row or db.get(models.EvaluationSubmission, submission_id):
        raise HTTPException(status_code=404, detail="submission not found")
    row.verified = True
    row.status = "verified"
    db.add(models.EvaluationAuditEvent(resource_id=row.id, tenant=_admin.tenant, actor=f"admin:{_admin.username}",
                                       action="submission.legacy_verified"))
    db.commit()
    _invalidate()
    return {"ok": True, "id": row.id, "status": row.status}


@router.post("/admin/submissions/{submission_id}/reject")
def admin_reject_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    _admin: models.AdminAccount = Depends(require_local_admin),
):
    """管理员拒绝（保留记录可追溯，不进榜单）。"""
    row = db.get(models.Submission, submission_id)
    if not row or db.get(models.EvaluationSubmission, submission_id):
        raise HTTPException(status_code=404, detail="submission not found")
    row.verified = False
    row.status = "rejected"
    db.add(models.EvaluationAuditEvent(resource_id=row.id, tenant=_admin.tenant, actor=f"admin:{_admin.username}",
                                       action="submission.legacy_rejected"))
    db.commit()
    _invalidate()
    return {"ok": True, "id": row.id, "status": row.status}


@router.delete("/submissions/{submission_id}")
def delete_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    _admin: models.AdminAccount = Depends(require_local_admin),
):
    """管理接口：下架测试 / 违规条目。"""
    row = db.get(models.Submission, submission_id)
    if not row or db.get(models.EvaluationSubmission, submission_id):
        raise HTTPException(status_code=404, detail="submission not found")
    db.delete(row)
    db.commit()
    _invalidate()
    return {"ok": True, "id": submission_id}
