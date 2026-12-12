"""Provision dedicated PostgreSQL privileges for execution, scoring, and export."""

from __future__ import annotations

import argparse
import re

from sqlalchemy import text

from .db import engine


_ROLE = re.compile(r"[a-z][a-z0-9_]{0,62}")
_COMMON = (
    "GRANT SELECT, UPDATE ON TABLE public.evaluation_jobs TO {role}",
    "GRANT SELECT, INSERT, UPDATE ON TABLE public.evaluation_job_timings TO {role}",
)
_GRANTS = {
    "execute": (
        "GRANT SELECT ON TABLE public.evaluation_plans TO {role}",
        "GRANT SELECT, UPDATE ON TABLE public.evaluations, public.evaluation_trials, public.trial_attempts TO {role}",
        "GRANT INSERT ON TABLE public.trial_attempts, public.evaluation_trace_refs, public.evaluation_jobs TO {role}",
        "GRANT SELECT, INSERT ON TABLE public.evaluation_submissions TO {role}",
        "GRANT INSERT ON TABLE public.submission_artifacts TO {role}",
        "GRANT SELECT (dataset_id, task_id, position, public) ON TABLE public.dataset_tasks TO {role}",
    ),
    "score": (
        "GRANT SELECT, INSERT ON TABLE public.judge_attempts TO {role}",
        "GRANT INSERT ON TABLE public.evaluation_jobs TO {role}",
        "GRANT SELECT ON TABLE public.evaluation_plans, public.evaluations, public.evaluation_trials, public.dataset_versions, "
        "public.dataset_tasks, public.submission_artifacts TO {role}",
        "GRANT SELECT ON TABLE public.evaluation_submissions, public.evidence_uploads, public.contents TO {role}",
        "GRANT UPDATE (scoring_status, trust_level) ON TABLE public.evaluation_submissions TO {role}",
        "GRANT UPDATE (assessment) ON TABLE public.evidence_uploads TO {role}",
        "GRANT UPDATE (data) ON TABLE public.contents TO {role}",
        "GRANT INSERT ON TABLE public.assessment_sets, public.assessments, public.evaluation_audit_events, "
        "public.submissions TO {role}",
        "GRANT SELECT (id) ON TABLE public.evaluation_audit_events TO {role}",
        "GRANT USAGE ON SEQUENCE public.evaluation_audit_events_id_seq TO {role}",
    ),
    "export": (
        "GRANT SELECT (dataset_id, task_id, public) ON TABLE public.dataset_tasks TO {role}",
        "GRANT INSERT ON TABLE public.evaluation_jobs TO {role}",
        "GRANT SELECT ON TABLE public.evaluations, public.evaluation_plans, public.evaluation_trials, "
        "public.trial_attempts, public.evaluation_submissions, public.assessment_sets, public.assessments, "
        "public.submission_artifacts TO {role}",
        "GRANT SELECT, UPDATE ON TABLE public.evaluation_trace_refs TO {role}",
    ),
}


def _check_login(connection, role):
    if connection.dialect.name != "postgresql":
        raise ValueError("Worker privileges require PostgreSQL")
    attributes = connection.execute(text(
        "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = :role",
    ), {"role": role}).one_or_none()
    if attributes is None or not attributes.rolcanlogin or any(attributes[1:]):
        raise ValueError("Use a dedicated, unprivileged PostgreSQL login")


def _check_permissions(connection, kind, role):
    visibility = connection.execute(text(
        "SELECT has_column_privilege(:role, 'public.dataset_tasks', 'golden', 'SELECT'), "
        "has_column_privilege(:role, 'public.dataset_tasks', 'rules', 'SELECT'), "
        "has_column_privilege(:role, 'public.dataset_versions', 'payload', 'SELECT'), "
        "has_table_privilege(:role, 'public.assessment_sets', 'INSERT'), "
        "has_table_privilege(:role, 'public.trial_attempts', 'INSERT'), "
        "has_table_privilege(:role, 'public.evaluation_trace_refs', 'UPDATE')",
    ), {"role": role}).one()
    permitted = (kind == "score",) * 4 + (kind == "execute", kind == "export")
    if tuple(visibility) != permitted:
        raise ValueError("Existing grants on this role conflict with the worker's privilege boundary")


def check_worker_database(kind, mode):
    if mode not in {"sqlite", "postgresql"}:
        raise ValueError("KB_WORKER_DATABASE_MODE must be sqlite or postgresql")
    if engine.dialect.name != mode:
        raise ValueError(f"{kind} Worker requires a {mode} connection for this deployment")
    with engine.connect() as connection:
        if mode == "postgresql":
            role = connection.scalar(text("SELECT current_user"))
            _check_login(connection, role)
            _check_permissions(connection, kind, role)
        connection.execute(text("SELECT id FROM evaluation_jobs LIMIT 0"))


def grant_worker_role(connection, kind, role):
    if not _ROLE.fullmatch(role):
        raise ValueError("PostgreSQL worker role names must use lower-case ASCII letters, digits and underscores")
    _check_login(connection, role)
    quoted = connection.dialect.identifier_preparer.quote(role)
    for statement in ("GRANT USAGE ON SCHEMA public TO {role}", *_COMMON, *_GRANTS[kind]):
        connection.exec_driver_sql(statement.format(role=quoted))
    _check_permissions(connection, kind, role)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=tuple(_GRANTS))
    parser.add_argument("role")
    args = parser.parse_args()
    with engine.begin() as connection:
        grant_worker_role(connection, args.kind, args.role)
    print(f"Provisioned {args.kind} privileges for {args.role}")


if __name__ == "__main__":
    main()
