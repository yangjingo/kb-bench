import os

from sqlalchemy import URL, create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DB_PATH = os.environ.get("KB_DB", os.path.join(os.path.dirname(__file__), "..", "kb.db"))
# Never silently initialize an empty SQLite database over a legacy deployment.
if any(os.getenv(key) for key in ("KB_DATABASE_URL", "KB_EXECUTE_DATABASE_URL", "KB_SCORE_DATABASE_URL",
                                 "KB_EXPORT_DATABASE_URL")):
    raise RuntimeError("Database URLs are no longer supported. Verify your SQLite data and configure KB_DB.")

engine = create_engine(URL.create("sqlite", database=DB_PATH), connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@event.listens_for(engine, "connect")
def _sqlite_pragma(dbapi_conn, _record):
    """WAL 模式：读写不互斥，提交更快。"""
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.close()


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
