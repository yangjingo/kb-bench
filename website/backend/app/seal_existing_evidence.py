"""Backfill content-addressed objects for existing structured submissions."""

from sqlalchemy import select

from .db import SessionLocal
from .evaluation_service import BundleReference, verify_bundle, archive_submission
from .evaluation_worker import archive_managed_run
from .models import EvaluationPlan, EvaluationSubmission, EvidenceUpload, SubmissionArtifact


def backfill(db):
    exists = select(SubmissionArtifact.submission_id).where(
        SubmissionArtifact.submission_id == EvaluationSubmission.id,
    ).exists()
    submissions = db.scalars(
        select(EvaluationSubmission).where(~exists, EvaluationSubmission.scoring_status == "scored")
        .order_by(EvaluationSubmission.id)
    )
    totals = {"managed": 0, "artifact": 0, "unavailable": 0}
    for submission in submissions:
        if submission.evaluation_id:
            archive_managed_run(db, submission)
            totals["managed"] += 1
        elif submission.upload_id:
            upload = db.get(EvidenceUpload, submission.upload_id)
            if upload is None or upload.archive is None:
                totals["unavailable"] += 1
                continue
            snapshot = db.get(EvaluationPlan, submission.plan_id).snapshot
            reference = BundleReference(plan_id=submission.plan_id, upload_id=upload.id,
                                        manifest_digest=upload.request_data["manifest_digest"])
            manifest = verify_bundle(upload.archive, reference, snapshot).manifest
            archive_submission(db, submission, upload.archive, manifest)
            totals["artifact"] += 1
    return totals


def main():
    with SessionLocal.begin() as db:
        totals = backfill(db)
    print(totals)


if __name__ == "__main__":
    main()
