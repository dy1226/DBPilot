"""DBPilot request and response schemas."""

from typing import Literal

from pydantic import BaseModel, Field

from app.core.enums import IntentLabel, QueryComplexity, RetrievalStrategy
from app.schemas.common import LatencyBreakdown, ModelTrace, TokenUsage
from app.schemas.diagnosis import Diagnosis, ReplayId, TargetId
from app.schemas.memory import MemoryInfo
from app.schemas.retrieval import Citation


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str
    name: str | None = None


class ChatRequest(BaseModel):
    model_config = {"extra": "forbid"}
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)
    user_id: str = Field(default="anonymous", min_length=1, max_length=64)
    target_id: TargetId | None = None
    replay_id: ReplayId | None = None
    stream: bool = False


class ChatResponse(BaseModel):
    diagnosis: Diagnosis | None = None
    answer: str
    session_id: str
    trace_id: str
    intent: IntentLabel | None = None
    complexity: QueryComplexity | None = None
    strategy: RetrievalStrategy | None = None
    citations: list[Citation] = Field(default_factory=list)
    pending_action: None = None
    refused: bool = False
    error_code: str | None = None
    memory: MemoryInfo = Field(default_factory=MemoryInfo)
    llm: ModelTrace = Field(default_factory=ModelTrace)
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    latency: LatencyBreakdown = Field(default_factory=LatencyBreakdown)
