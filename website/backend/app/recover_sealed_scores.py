"""Requeue sealed submissions whose scoring task predates artifact-aware workers."""

from sqlalchemy import select

from .db import SessionLocal
from .evaluation_queue import SCORING_JOBS
from .models import AssessmentSet, EvaluationJob, EvaluationSubmission, EvidenceUpload, SubmissionArtifact


def recover(db):
    assessed = select(AssessmentSet.id).where(AssessmentSet.submission_id == EvaluationSubmission.id).exists()
    statement = (
        select(EvaluationJob, EvaluationSubmission)
        .join(EvaluationSubmission, EvaluationSubmission.id == EvaluationJob.resource_id)
        .join(SubmissionArtifact, SubmissionArtifact.submission_id == EvaluationSubmission.id)
        .where(EvaluationJob.kind == SCORING_JOBS[1], EvaluationSubmission.scoring_status.in_(("pending", "failed")),
               ~assessed)
    )
    if db.bind.dialect.name == "postgresql":
        statement = statement.with_for_update(of=(EvaluationJob, EvaluationSubmission))
    recovered = []
    for job, submission in db.execute(statement):
        if job.payload.get("operation") == "rescore":
            continue
        job.kind, job.status, job.lease_until = SCORING_JOBS[0], "queued", None
        job.fence += 1
        job.try_limit = job.fence + 3
        submission.scoring_status = "pending"
        if submission.upload_id:
            upload = db.get(EvidenceUpload, submission.upload_id)
            if upload and upload.assessment:
                upload.assessment = {**upload.assessment, "status": "pending"}
        recovered.append(submission.id)
    return recovered


def main():
    with SessionLocal.begin() as db:
        recovered = recover(db)
    print(f"Requeued {len(recovered)} sealed submissions")


if __name__ == "__main__":
    main()
