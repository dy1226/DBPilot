"""Shared agent state passed between graph nodes."""

from datetime import datetime
from typing import Any, Literal, TypedDict

from app.core.enums import QueryComplexity, RetrievalStrategy
from app.schemas.agent import IntentResult, ToolResult
from app.schemas.common import LatencyBreakdown, ModelTrace, TokenUsage
from app.schemas.diagnosis import AgentTrace, Diagnosis, Observation, ReplayId, TargetId
from app.schemas.memory import Checkpoint, MemoryInfo
from app.schemas.retrieval import Citation, RetrievedChunk


class AgentState(TypedDict, total=False):
    """Per-request DBPilot graph state."""

    component: str | None
    run_id: str
    metric: str | None
    target_id: TargetId
    agent: AgentTrace
    candidates: list[str]
    deadline: float
    selected_by: Literal["rules", "model", "fallback"]
    sampled_from: datetime
    guide: str
    replay_id: ReplayId
    observations: list[Observation]
    diagnosis: Diagnosis
    trace_id: str
    session_id: str
    user_id: str
    user_query: str
    context: Checkpoint
    memory: MemoryInfo
    pending_task: str
    local_answer: str
    summary: str
    intent: IntentResult | None
    strategy: RetrievalStrategy | None
    query_complexity: QueryComplexity | None
    rewritten_queries: list[str]
    retrieved_chunks: list[RetrievedChunk]
    tool_results: list[ToolResult]
    final_answer: str | None
    citations: list[Citation]
    refused: bool
    error: str | None
    step_count: int
    llm: ModelTrace
    token_usage: TokenUsage
    latency: LatencyBreakdown
    extra: dict[str, Any]
