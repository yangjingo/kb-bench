"""A legacy snapshot can upgrade and roll back without rewriting task identifiers."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

from app import db


def test_public_cursor_migration(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'cursor.db').as_posix()}")
    monkeypatch.setattr(db, "engine", engine)
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    command.upgrade(config, "20261214_07")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO dataset_tasks (dataset_id, task_id, position, public, golden, rules) VALUES (?,?,?,?,?,?)",
            ("old", "internal", 1, '{"id":"external","status":"ACCEPTED"}', "{}", "{}"))
    for direction, target, present in [(command.upgrade, "head", True), (command.downgrade, "20261214_07", False)]:
        direction(config, target)
        with engine.connect() as conn:
            names = conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='index'").scalars().all()
            assert ("ix_dataset_tasks_public_cursor" in names) == present
            assert conn.exec_driver_sql("SELECT task_id, json_extract(public,'$.id') FROM dataset_tasks").one() == (
                "internal", "external")
    engine.dispose()
