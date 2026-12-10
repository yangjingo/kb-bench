"""Browser administrator sessions and tenant-scoped CLI token management."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from getpass import getpass
from threading import BoundedSemaphore
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import SessionLocal, get_db
from .models import (
    AdminAccount, AdminSession, AssessmentSet, EvaluationPlan, EvaluationSubmission, ManagedEvaluationToken,
    SubmissionTokenUsage,
)
from .submission_quota import SUBMISSION_LIMIT

router = APIRouter(prefix="/api/auth", tags=["admin auth"])
ADMIN_COOKIE = "kb_admin_session"
SESSION_SECONDS = 8 * 60 * 60
LOGIN_LOCK_SECONDS = 5 * 60
PASSWORD_MAX_LENGTH = 256
IDENTIFIER = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$"
Identifier = Annotated[str, Field(pattern=IDENTIFIER)]
Password = Annotated[str, Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)]
TokenScope = Literal["eval:run", "eval:read", "submission:write", "dataset:read", "trace:read", "certified:run", "answers:read"]
_password_slots = BoundedSemaphore(2)


class LoginRequest(BaseModel):
    username: Identifier
    password: Password


class ChangePasswordRequest(BaseModel):
    current_password: Password
    new_password: Password


class IssueTokenRequest(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    actor: Identifier
    scopes: Annotated[list[TokenScope], Field(min_length=1, max_length=7)]
    expires_in_days: Annotated[int, Field(ge=1, le=365)] = 30


def auth_error(status, code, message, *, headers=None):
    raise HTTPException(status, detail={"code": code, "message": message}, headers=headers)


def utc(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def secret_digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _password_hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=2**15, r=8, p=3,
                          maxmem=64 * 1024 * 1024, dklen=32).hex()


def _new_hash(password):
    salt = secrets.token_hex(16)
    return salt, _password_hash(password, salt)


def _lock_account(db, username):
    return db.scalar(select(AdminAccount).where(AdminAccount.username == username)
                     .with_for_update().execution_options(populate_existing=True))


@contextmanager
def _password_attempt():
    if not _password_slots.acquire(blocking=False):
        auth_error(429, "LOGIN_BUSY", "密码验证请求较多，请稍后重试", headers={"Retry-After": "2"})
    try:
        yield
    finally:
        _password_slots.release()


def _check_password(db, account, password, now):
    if account and account.locked_until and utc(account.locked_until) > now:
        auth_error(429, "LOGIN_THROTTLED", "密码验证尝试次数过多，请稍后重试",
                   headers={"Retry-After": str(max(1, int((utc(account.locked_until) - now).total_seconds())))})
    salt = account.password_salt if account else "0" * 32
    expected = account.password_hash if account else "0" * 64
    if secrets.compare_digest(_password_hash(password, salt), expected) and account is not None:
        return True
    if account:
        account.failed_attempts = 1 if account.locked_until else account.failed_attempts + 1
        account.locked_until = now + timedelta(seconds=LOGIN_LOCK_SECONDS) if account.failed_attempts >= 5 else None
        db.commit()
    return False


def set_admin_password(db, username, tenant, password, *, reset=False):
    if not re.fullmatch(IDENTIFIER, username) or not re.fullmatch(IDENTIFIER, tenant):
        raise ValueError("管理员用户名和租户只能包含字母、数字、点、下划线或连字符，最多 64 字符")
    if not 1 <= len(password) <= PASSWORD_MAX_LENGTH:
        raise ValueError(f"管理员密码不能为空，最多 {PASSWORD_MAX_LENGTH} 个字符")
    account = _lock_account(db, username)
    if account and not reset:
        raise ValueError("管理员已存在。重设密码时使用 --reset")
    if account and account.tenant != tenant:
        raise ValueError("重设密码时须使用该账号原有的租户")
    if account is None:
        account = AdminAccount(username=username, tenant=tenant)
        db.add(account)
    account.password_salt, account.password_hash = _new_hash(password)
    account.failed_attempts, account.locked_until = 0, None
    db.execute(delete(AdminSession).where(AdminSession.username == username))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ValueError("管理员已存在") from None


def _browser_origin(request: Request) -> str:
    origin = (os.getenv("KB_ADMIN_ORIGIN") or f"{request.url.scheme}://{request.url.netloc}").rstrip("/")
    if request.headers.get("origin") != origin:
        auth_error(403, "ORIGIN_REQUIRED", "请从评测站点发起管理员操作")
    return origin


def _session_digest(request: Request) -> str | None:
    value = request.cookies.get(ADMIN_COOKIE, "")
    return secret_digest(value) if len(value) == 43 else None


def signed_in_admin(db: Session, request: Request) -> AdminAccount | None:
    digest = _session_digest(request)
    if digest is None:
        return None
    admin = db.scalar(select(AdminAccount).join(AdminSession).where(
        AdminSession.digest == digest, AdminSession.expires_at > datetime.now(timezone.utc),
    ))
    if admin and request.method not in {"GET", "HEAD", "OPTIONS"}:
        _browser_origin(request)
    return admin


def require_admin(request: Request, db: Session = Depends(get_db)) -> AdminAccount:
    admin = signed_in_admin(db, request)
    if admin is None:
        auth_error(401, "ADMIN_LOGIN_REQUIRED", "请先登录管理后台")
    return admin


def require_local_admin(admin: AdminAccount = Depends(require_admin)) -> AdminAccount:
    if admin.tenant != "local":
        auth_error(403, "INSUFFICIENT_SCOPE", "此操作属于 local 租户")
    return admin


def _view(admin):
    return {"username": admin.username, "tenant": admin.tenant}


@router.get("/session")
def admin_session(request: Request, db: Session = Depends(get_db)):
    admin = signed_in_admin(db, request)
    return {"user": _view(admin) if admin else None}


@router.post("/login")
def admin_login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    origin = urlsplit(_browser_origin(request))
    secure = origin.scheme == "https"
    if not secure and origin.hostname not in {"localhost", "127.0.0.1", "::1"}:
        auth_error(403, "HTTPS_REQUIRED", "管理员登录需要 HTTPS")
    with _password_attempt():
        account = _lock_account(db, body.username)
        now = datetime.now(timezone.utc)
        if not _check_password(db, account, body.password, now):
            auth_error(401, "INVALID_CREDENTIALS", "用户名或密码错误")
        account.failed_attempts, account.locked_until = 0, None
        db.execute(delete(AdminSession).where(AdminSession.username == account.username, AdminSession.expires_at <= now))
        if previous := _session_digest(request):
            db.execute(delete(AdminSession).where(AdminSession.digest == previous))
        token = secrets.token_urlsafe(32)
        db.add(AdminSession(digest=secret_digest(token), username=account.username,
                            expires_at=now + timedelta(seconds=SESSION_SECONDS)))
        db.commit()
    response.set_cookie(ADMIN_COOKIE, token, max_age=SESSION_SECONDS, path="/api",
                        httponly=True, secure=secure, samesite="strict")
    return {"user": _view(account)}


@router.post("/logout")
def admin_logout(request: Request, response: Response, db: Session = Depends(get_db)):
    origin = _browser_origin(request)
    if digest := _session_digest(request):
        db.execute(delete(AdminSession).where(AdminSession.digest == digest))
        db.commit()
    _clear_session_cookie(response, origin)
    return {"ok": True}


def _clear_session_cookie(response, origin):
    response.delete_cookie(ADMIN_COOKIE, path="/api", httponly=True, secure=origin.startswith("https://"), samesite="strict")


@router.post("/password")
def admin_change_password(body: ChangePasswordRequest, request: Request, response: Response,
                          admin: AdminAccount = Depends(require_admin), db: Session = Depends(get_db)):
    with _password_attempt():
        account = _lock_account(db, admin.username)
        if account is None:
            auth_error(401, "ADMIN_LOGIN_REQUIRED", "请先登录管理后台")
        if not _check_password(db, account, body.current_password, datetime.now(timezone.utc)):
            auth_error(403, "INCORRECT_PASSWORD", "当前密码错误")
        if body.current_password == body.new_password:
            auth_error(422, "PASSWORD_UNCHANGED", "新密码须与当前密码不同")
        salt, digest = _new_hash(body.new_password)
        changed = db.execute(update(AdminAccount).where(
            AdminAccount.username == account.username, AdminAccount.password_hash == account.password_hash,
        ).values(password_salt=salt, password_hash=digest, failed_attempts=0, locked_until=None)
            .returning(AdminAccount.username)).scalar_one_or_none()
        if changed is None:
            auth_error(409, "PASSWORD_CHANGED", "密码已更新，请用最新密码重新登录")
        db.execute(delete(AdminSession).where(AdminSession.username == account.username))
        db.commit()
    _clear_session_cookie(response, request.headers["origin"])
    return {"ok": True}


def _token_view(row, used=0):
    return {
        "id": row.id, "name": row.name, "actor": row.actor, "scopes": row.scopes, "issued_by": row.issued_by,
        "created_at": utc(row.created_at), "expires_at": utc(row.expires_at),
        "revoked_at": utc(row.revoked_at) if row.revoked_at else None,
        "submission_limit": SUBMISSION_LIMIT,
        "submissions_used": used,
        "submissions_remaining": SUBMISSION_LIMIT - used,
    }


@router.get("/tokens")
def admin_tokens(admin: AdminAccount = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.execute(select(ManagedEvaluationToken, SubmissionTokenUsage.used)
                      .outerjoin(SubmissionTokenUsage, SubmissionTokenUsage.token_digest == ManagedEvaluationToken.digest)
                      .where(ManagedEvaluationToken.tenant == admin.tenant)
                      .order_by(ManagedEvaluationToken.created_at.desc(), ManagedEvaluationToken.id))
    return {"items": [_token_view(row, used or 0) for row, used in rows]}


@router.post("/tokens", status_code=201)
def issue_token(body: IssueTokenRequest, admin: AdminAccount = Depends(require_admin), db: Session = Depends(get_db)):
    if not body.name.strip():
        auth_error(422, "TOKEN_NAME_REQUIRED", "请输入令牌用途")
    token = "kb_" + secrets.token_urlsafe(32)
    row = ManagedEvaluationToken(
        id="tok_" + secrets.token_hex(16), digest=secret_digest(token), name=body.name.strip(),
        tenant=admin.tenant, actor=body.actor, scopes=sorted(set(body.scopes)), issued_by=admin.username,
        expires_at=datetime.now(timezone.utc) + timedelta(days=body.expires_in_days),
    )
    db.add(row)
    db.commit()
    return {**_token_view(row), "token": token}


@router.delete("/tokens/{token_id}")
def revoke_token(token_id: str, admin: AdminAccount = Depends(require_admin), db: Session = Depends(get_db)):
    predicate = (ManagedEvaluationToken.id == token_id, ManagedEvaluationToken.tenant == admin.tenant)
    db.execute(update(ManagedEvaluationToken).where(*predicate, ManagedEvaluationToken.revoked_at.is_(None))
               .values(revoked_at=datetime.now(timezone.utc)))
    row = db.scalar(select(ManagedEvaluationToken).where(*predicate))
    if row is None:
        auth_error(404, "TOKEN_NOT_FOUND", "未找到该令牌")
    usage = db.get(SubmissionTokenUsage, row.digest)
    used = usage.used if usage else 0
    db.commit()
    return _token_view(row, used)


@router.get("/mlflow", include_in_schema=False)
def admin_mlflow(submission_id: Identifier | None = None, admin: AdminAccount = Depends(require_admin),
                 db: Session = Depends(get_db)):
    from .services.mlflow_service import info

    ui_url = info()["evaluation_ui_url"]
    if submission_id is None:
        return RedirectResponse(ui_url, status_code=303)

    submission = db.get(EvaluationSubmission, submission_id)
    if submission is None or submission.tenant != admin.tenant:
        auth_error(404, "SUBMISSION_NOT_FOUND", "找不到该提交")
    plan = db.get(EvaluationPlan, submission.plan_id)
    score = db.scalar(select(AssessmentSet).where(AssessmentSet.submission_id == submission.id)
                      .order_by(AssessmentSet.created_at.desc(), AssessmentSet.id.desc()).limit(1))
    if plan.snapshot.get("visibility") != "public" or score is None:
        auth_error(404, "MLFLOW_SCORE_NOT_FOUND", "该提交暂无可查看的 MLflow 评分")

    from mlflow import MlflowClient
    from mlflow.exceptions import MlflowException

    from .mlflow_score_runs import find_score_run

    tracking_uri = os.environ.get("KB_EVAL_MLFLOW_TRACKING_URI") or ui_url.split("#", 1)[0]
    try:
        run = find_score_run(MlflowClient(tracking_uri=tracking_uri), score, submission, plan.snapshot)
    except MlflowException:
        auth_error(503, "MLFLOW_UNAVAILABLE", "暂时无法连接 MLflow 评分服务")
    if run is None:
        auth_error(404, "MLFLOW_SCORE_NOT_FOUND", "该评分尚未同步到 MLflow")
    base_url = ui_url.split("#", 1)[0].rstrip("/")
    return RedirectResponse(f"{base_url}/#/experiments/{run.experiment_id}/runs/{run.run_id}", status_code=303)


def main():
    parser = argparse.ArgumentParser(description="初始化或重设 KB-Bench 管理员密码")
    parser.add_argument("username")
    parser.add_argument("--tenant", default="local")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    password = getpass("管理员密码: ")
    if password != getpass("确认管理员密码: "):
        parser.error("两次密码不一致")
    try:
        with SessionLocal() as db:
            set_admin_password(db, args.username, args.tenant, password, reset=args.reset)
    except ValueError as error:
        parser.error(str(error))
    print("管理员密码已保存")


if __name__ == "__main__":
    main()
