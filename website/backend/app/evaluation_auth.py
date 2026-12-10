"""Authentication and resource authorization for the evaluation API."""

import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from ipaddress import ip_address

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import secret_digest, signed_in_admin
from .db import get_db
from .models import ManagedEvaluationToken


def fail(status, code, message, *, headers=None):
    raise HTTPException(status, detail={"code": code, "message": message}, headers=headers)


@dataclass(frozen=True)
class Principal:
    tenant: str
    actor: str
    scopes: frozenset[str]
    auth_kind: str = "token"
    token_digest: str | None = None

    @property
    def identity(self):
        return json.dumps([self.tenant, self.actor], ensure_ascii=False, separators=(",", ":"))

    def has(self, scope):
        if scope in {"submission:review", "answers:read"} and self.auth_kind == "legacy":
            return False
        return "*" in self.scopes or scope in self.scopes


ANONYMOUS = Principal("", "", frozenset())


def operation_id(route):
    return route.name


def legacy_token(request):
    configured = os.environ.get("KB_API_TOKEN")
    if configured is not None:
        return configured or None
    if request.client:
        try:
            host = ip_address(request.client.host)
            mapped = getattr(host, "ipv4_mapped", None)
            if (mapped or host).is_loopback:
                return "dev-token"
        except ValueError:
            pass
    return None


def authenticate(
    request: Request,
    x_api_token: str = Header(default="", include_in_schema=False),
    authorization: str = Header(default=""),
    db: Session = Depends(get_db),
):
    scheme, _, bearer = authorization.partition(" ")
    if authorization and (scheme.lower() != "bearer" or not bearer or x_api_token and x_api_token != bearer):
        fail(401, "INVALID_TOKEN", "无效的身份令牌")
    token = bearer or x_api_token
    if not token:
        if admin := signed_in_admin(db, request):
            return Principal(admin.tenant, f"admin:{admin.username}", frozenset({
                "submission:review", "eval:read", "dataset:read", "dataset:publish", "trace:read",
            }), "session")
        return ANONYMOUS
    digest = secret_digest(token)
    entries = os.environ.get("KB_EVAL_TOKENS")
    if entries is not None:
        tokens = json.loads(entries)
        for candidate, policy in tokens.items():
            if secrets.compare_digest(candidate.encode(), token.encode()):
                return Principal(policy["tenant"], policy["actor"], frozenset(policy["scopes"]), token_digest=digest)
    if token.startswith("kb_") and len(token) == 46:
        record = db.scalar(select(ManagedEvaluationToken).where(
            ManagedEvaluationToken.digest == digest, ManagedEvaluationToken.revoked_at.is_(None),
            ManagedEvaluationToken.expires_at > datetime.now(timezone.utc),
        ))
        if record:
            return Principal(record.tenant, record.actor, frozenset(record.scopes), token_digest=digest)
    if entries is None:
        expected = legacy_token(request)
        if expected and secrets.compare_digest(expected.encode(), token.encode()):
            return Principal("local", "local", frozenset({"*"}), "legacy", token_digest=digest)
    fail(401, "INVALID_TOKEN", "无效的身份令牌")


def require(principal, scope):
    if not principal.actor:
        fail(401, "AUTH_REQUIRED", "需要身份令牌")
    if not principal.has(scope):
        fail(403, "INSUFFICIENT_SCOPE", "令牌没有该操作权限")


def owns(principal, value):
    if value.get("tenant", "local") != principal.tenant:
        return False
    return value.get("actor", "local") == principal.actor or principal.has("submission:review")
