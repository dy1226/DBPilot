"""Public replay reports and trusted, local scenario data."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, NonNegativeInt

TargetId = Literal["orders-lab", "cache-lab"]
ReplayId = Literal["A", "B", "C", "D", "E", "F"]


class Scenario(BaseModel):
    component: Literal["mysql", "redis"]
    target: str
    start: datetime | None
    end: datetime
    samples: dict[str, dict[str, NonNegativeInt]]


class Observation(BaseModel):
    tool: str
    status: Literal["ok", "unavailable", "stale", "denied", "empty"]
    sampled_at: datetime | None = None
    policy: str | None = None
    values: dict[str, NonNegativeInt]


class CheckStep(BaseModel):
    guide: str
    selected_by: Literal["rules", "model", "fallback"]
    tools: list[str]
    finding: str
    start: datetime | None
    end: datetime
    missing: list[str]
    summary: str


class AgentTrace(BaseModel):
    steps: list[CheckStep] = []
    plans: int = 0
    tool_calls: int = 0
    stop: str = ""


class Diagnosis(BaseModel):
    agent: AgentTrace | None = None
    source: Literal["replay", "live"] = "replay"
    run_id: str | None = None
    replay_id: ReplayId | None = None
    target: str
    start: datetime | None
    end: datetime
    observations: list[Observation]
    finding: Literal[
        "metric",
        "instance_limit",
        "pool_wait",
        "eviction",
        "insufficient",
        "both_saturated",
        "lock_wait",
        "slow_commands",
        "no_signal",
        "expiration",
        "hot_inventory",
        "slow_sql",
        "full_scan",
        "cache_avalanche",
        "cache_breakdown",
        "cache_penetration",
        "connection_pressure",
        "redis_unavailable",
    ]
    confidence: Literal["likely", "unknown", "observed"]
    missing: list[str]
    next_step: str
