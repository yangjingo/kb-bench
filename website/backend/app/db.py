import os

from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DB_PATH = os.environ.get("KB_DB", os.path.join(os.path.dirname(__file__), "..", "kb.db"))
DATABASE_URL = os.environ.get("KB_DATABASE_URL") or f"sqlite:///{DB_PATH}"
engine = create_engine(DATABASE_URL, **(
    {"connect_args": {"check_same_thread": False}}
    if DATABASE_URL.startswith("sqlite:") else {"pool_pre_ping": True}
))
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _sqlite_pragma(dbapi_conn, _record):
    """WAL 模式：读写不互斥，提交更快。"""
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.close()


if engine.dialect.name == "sqlite":
    event.listen(engine, "connect", _sqlite_pragma)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
