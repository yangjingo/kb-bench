from pydantic import BaseModel


class ChatIn(BaseModel):
    question_id: str = ""
    question: str = ""
    model: str
    harness: str
