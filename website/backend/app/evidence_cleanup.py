"""Reclaim expired staging slots while retaining every accepted submission."""

from datetime import datetime, timezone

from sqlalchemy import select

from .db import SessionLocal
from .models import EvaluationSubmission, EvidenceUpload


def purge_expired_uploads(db, *, now=None, limit=200):
    cutoff = (now or datetime.now(timezone.utc)).isoformat()
    used = select(EvaluationSubmission.id).where(EvaluationSubmission.upload_id == EvidenceUpload.id).exists()
    candidates = (
        select(EvidenceUpload).where(EvidenceUpload.request_data["expires_at"].as_string() <= cutoff, ~used)
        .order_by(EvidenceUpload.request_data["expires_at"].as_string()).limit(limit)
    )
    if db.bind.dialect.name == "postgresql":
        candidates = candidates.with_for_update(skip_locked=True)
    removed = 0
    for row in db.scalars(candidates):
        if not row.assessment:
            db.delete(row)
            removed += 1
    return removed


def main():
    with SessionLocal.begin() as session:
        print(f"Purged {purge_expired_uploads(session)} expired evidence upload slots")


if __name__ == "__main__":
    main()
