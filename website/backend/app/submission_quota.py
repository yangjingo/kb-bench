"""Charge one submission to a token in the caller's transaction."""

from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .models import SubmissionTokenUsage


SUBMISSION_LIMIT = 10


def consume_submission_slot(db, token_digest: str | None) -> None:
    if token_digest is None:
        raise HTTPException(403, detail={"code": "SUBMISSION_TOKEN_REQUIRED", "message": "提交需要评测令牌"})
    inserts = {"postgresql": postgres_insert, "sqlite": sqlite_insert}
    insert = inserts[db.bind.dialect.name]
    table = SubmissionTokenUsage.__table__
    statement = insert(table).values(token_digest=token_digest, used=1).on_conflict_do_update(
        index_elements=[table.c.token_digest],
        set_={"used": table.c.used + 1},
        where=table.c.used < SUBMISSION_LIMIT,
    ).returning(table.c.used)
    if db.execute(statement).scalar_one_or_none() is None:
        raise HTTPException(403, detail={
            "code": "SUBMISSION_TOKEN_LIMIT_REACHED",
            "message": f"该评测令牌已达到 {SUBMISSION_LIMIT} 次提交上限",
        })
