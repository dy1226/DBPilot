"""Shared agent state passed between graph nodes."""

from datetime import datetime
from typing import Any, TypedDict

from app.core.enums import QueryComplexity, RetrievalStrategy
from app.schemas.agent import IntentResult, ToolResult
from app.schemas.common import LatencyBreakdown, TokenUsage
from app.schemas.diagnosis import Diagnosis, Observation, ReplayId, TargetId
from app.schemas.retrieval import Citation, RetrievedChunk


class AgentState(TypedDict, total=False):
    """Per-request DBPilot graph state."""

    component: str | None
    run_id: str
    metric: str | None
    target_id: TargetId
    sampled_from: datetime
    guide: str
    replay_id: ReplayId
    observations: list[Observation]
    diagnosis: Diagnosis
    trace_id: str
    session_id: str
    user_id: str
    user_query: str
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
    token_usage: TokenUsage
    latency: LatencyBreakdown
    extra: dict[str, Any]
