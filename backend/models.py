from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    awb: str = Field(min_length=1, max_length=20)
    conversation_id: str | None = None
    message: str = Field(min_length=1, max_length=3000)


class ChatResponse(BaseModel):
    conversation_id: str
    reply: str


class OperatorMessage(BaseModel):
    text: str = Field(min_length=1, max_length=3000)