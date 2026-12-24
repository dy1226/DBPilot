"""Public replay reports and trusted, local scenario data."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, NonNegativeInt

ReplayId = Literal["A", "B", "C", "D"]


class Scenario(BaseModel):
    component: Literal["mysql", "redis"]
    target: str
    start: datetime | None
    end: datetime
    samples: dict[str, dict[str, NonNegativeInt]]


class Observation(BaseModel):
    tool: str
    status: Literal["ok", "unavailable"]
    values: dict[str, NonNegativeInt]


class Diagnosis(BaseModel):
    source: Literal["replay"] = "replay"
    replay_id: ReplayId
    target: str
    start: datetime | None
    end: datetime
    observations: list[Observation]
    finding: Literal["instance_limit", "pool_wait", "eviction", "insufficient", "both_saturated"]
    confidence: Literal["likely", "unknown"]
    missing: list[str]
    next_step: str
