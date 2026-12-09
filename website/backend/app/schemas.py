from pydantic import BaseModel, Field


class ResultItem(BaseModel):
    id: str
    pass_: bool = Field(alias="pass")
    retrieval_hit: bool | None = None
    difficulty: str | None = None
    question_type: str | None = None

    model_config = {"populate_by_name": True}


class SubmissionIn(BaseModel):
    model: str
    harness: str
    evalset_version: str = "demo950"
    config: str = ""
    date: str = ""
    note: str = ""
    sha256: str = ""  # 提交所用评测集快照哈希（用于一致性校验）
    verified: bool = False  # 管理员/可信通道直达核实态；默认 pending 待审
    by_difficulty: dict[str, float] = Field(default_factory=dict)
    by_type: dict[str, float] = Field(default_factory=dict)
    injection_rate: float = 0.0
    refuse_rate: float = 0.0
    avg_steps: float = 0.0
    results: list[ResultItem] = Field(default_factory=list)


class SubmissionOut(BaseModel):
    id: str
    overall: float
    retrieval_hit: float
    total: int
    passed: int
    status: str


class VoteIn(BaseModel):
    question_id: str
    combo_a: str
    combo_b: str
    vote: str  # a | b | tie | bad


class TallyOut(BaseModel):
    a: int
    b: int
    tie: int
    bad: int


class SampleIn(BaseModel):
    n: int = Field(default=5, ge=1, le=10)


class QuestionIn(BaseModel):
    """体验场题库条目（与 seed.load_bank 输出同构 + 版本标记）。"""

    id: str
    q: str
    ref: str = ""
    level: str = "L1"
    type: str = "fact"
    domain: str = ""
    metric: str = ""
    evidence_text: str = ""
    evalset_version: str = ""


class QuestionsBulkIn(BaseModel):
    mode: str = "merge"  # merge = 按 id 覆盖合并；replace = 清空后导入
    questions: list[QuestionIn] = Field(default_factory=list)


class AnswerIn(BaseModel):
    question_id: str
    model: str  # dsv41 | glm51 | qwen4
    harness: str  # PI | OpenCode | DSH | AICO | AIDO | AIDA


class ChatIn(BaseModel):
    question_id: str = ""  # 题库选题（证据直供）
    question: str = ""  # 用户自由输入（通用知识模式）
    model: str
    harness: str
