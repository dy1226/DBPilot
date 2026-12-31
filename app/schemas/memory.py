"""Bounded conversation checkpoints. Never store model output or execution authority here."""

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from app.schemas.diagnosis import ReplayId, TargetId
from app.schemas.retrieval import Citation


class MemoryInfo(BaseModel):
    turn: int = 1
    action: str = "new"
    referenced_turn: int | None = None
    observed_at: datetime | None = None
    expired: bool = False
    scope_changed: bool = False
    saved: bool = True


class Snapshot(BaseModel):
    turn: int
    captured: AwareDatetime
    end: AwareDatetime
    finding: str
    metric: str | None
    evidence: str
    missing: list[str]
    next_step: str
    tools: list[str]
    metrics: dict[str, int] = Field(default_factory=dict)
    checks: list[str] = Field(default_factory=list)
    references: list[Citation]
    repeat: str


class Checkpoint(BaseModel):
    version: Literal["m8"]
    turn: int = 0
    component: Literal["mysql", "redis"] | None = None
    replay_id: ReplayId | None = None
    target_id: TargetId | None = None
    updated: AwareDatetime
    snapshots: list[Snapshot] = Field(default_factory=list, max_length=8)
    topic: str = ""
    pending: str = ""
    recent: list[str] = Field(default_factory=list, max_length=8)
