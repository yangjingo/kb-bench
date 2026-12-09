from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Content(Base):
    """低频结构化内容（知识域/难度/题型/示例等），key-value JSON 存储。"""

    __tablename__ = "contents"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[dict | list] = mapped_column(JSON)


class Submission(Base):
    """榜单主表：一条 = 一个 Model × Harness 组合在一个评测集版本上的结果。"""

    __tablename__ = "submissions"
    id: Mapped[str] = mapped_column(String(140), primary_key=True)
    model: Mapped[str] = mapped_column(String(120))
    harness: Mapped[str] = mapped_column(String(120))
    type: Mapped[str] = mapped_column(String(20), default="real")  # baseline | mock | real
    evalset_version: Mapped[str] = mapped_column(String(40), default="demo950")
    config: Mapped[str] = mapped_column(String(200), default="")
    overall: Mapped[float] = mapped_column(Float, default=0.0)
    retrieval_hit: Mapped[float] = mapped_column(Float, default=0.0)
    by_difficulty: Mapped[dict] = mapped_column(JSON, default=dict)
    by_type: Mapped[dict] = mapped_column(JSON, default=dict)
    injection_rate: Mapped[float] = mapped_column(Float, default=0.0)
    refuse_rate: Mapped[float] = mapped_column(Float, default=0.0)
    avg_steps: Mapped[float] = mapped_column(Float, default=0.0)
    date: Mapped[str] = mapped_column(String(20), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="verified")  # verified | pending | rejected


class Faq(Base):
    __tablename__ = "faqs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    sort: Mapped[int] = mapped_column(Integer, default=0)


class ChangelogEntry(Base):
    __tablename__ = "changelog_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[str] = mapped_column(String(20))
    tag: Mapped[str] = mapped_column(String(20), default="site")
    title: Mapped[str] = mapped_column(Text)
    items: Mapped[list] = mapped_column(JSON, default=list)


class Vote(Base):
    """体验场盲测投票：票数服务端累计（替代 localStorage）。"""

    __tablename__ = "votes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question_id: Mapped[str] = mapped_column(String(64), index=True)
    combo_a: Mapped[str] = mapped_column(String(120))
    combo_b: Mapped[str] = mapped_column(String(120))
    vote: Mapped[str] = mapped_column(String(10))  # a | b | tie | bad
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Roster(Base):
    """待评测名单（预留槽位）。"""

    __tablename__ = "roster"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(40))  # 模型 | Harness
    status: Mapped[str] = mapped_column(String(20), default="预留")
    note: Mapped[str] = mapped_column(Text, default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)
