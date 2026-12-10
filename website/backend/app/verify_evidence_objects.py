"""Audit every submission artifact against its restored content store."""

from sqlalchemy import select

from .db import SessionLocal
from .evidence_store import EvidenceUnavailable, read_object
from .models import SubmissionArtifact


def main():
    verified, failures = 0, []
    with SessionLocal() as db:
        for item in db.scalars(select(SubmissionArtifact).order_by(SubmissionArtifact.submission_id)):
            try:
                read_object(item.tenant, item.sha256, item.size)
            except EvidenceUnavailable:
                failures.append(item.submission_id)
            else:
                verified += 1
    print(f"Verified {verified} sealed submissions")
    if failures:
        print("Missing or mismatched submission artifacts: " + ", ".join(failures))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
