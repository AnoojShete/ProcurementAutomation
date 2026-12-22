from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, Field

# A question longer than this is refused (422) before it reaches the model:
# each message is an LLM call, so its size is a cost an attacker controls.
MAX_MESSAGE_CHARS = 2000


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    # A UUID the server gave out earlier; anything else is refused (422).
    session_id: Optional[str] = Field(
        default=None, pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

class ChatMessageOut(BaseModel):
    role: str
    content: str

class ChatResponse(BaseModel):
    session_id: str
    message: str
    history: List[ChatMessageOut]

class ChatSessionOut(BaseModel):
    id: str
    title: Optional[str] = None
    updated_at: Optional[datetime] = None

class ChatSessionDetail(ChatSessionOut):
    messages: List[ChatMessageOut]
