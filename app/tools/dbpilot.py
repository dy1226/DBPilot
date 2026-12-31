"""Read-only observation tools. A request can select only a known fixture."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, TypeAdapter

from app.schemas.agent import ToolResult
from app.schemas.diagnosis import ReplayId, Scenario
from app.tools.base import Tool, ToolContext
from app.tools.registry import ToolRegistry

TOOLS = {
    "mysql": ("mysql.connection_summary", "app.pool_summary"),
    "redis": ("redis.memory_summary",),
}


EXTRA = {"mysql": "mysql.lock_summary", "redis": "redis.latency_summary"}


def load_replays() -> dict[ReplayId, Scenario]:
    path = Path("datasets/dbpilot/scenarios/replays.json")
    return TypeAdapter(dict[ReplayId, Scenario]).validate_json(path.read_bytes())


class ReplayInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    replay_id: ReplayId


class ReplayTool(Tool):
    description = "读取固定回放窗口内的脱敏指标摘要"
    input_model = ReplayInput

    def __init__(self, name: str, cases: dict[ReplayId, Scenario]):
        self.name = name
        self.cases = cases

    async def execute(self, parsed: BaseModel, context: ToolContext) -> ToolResult:
        assert isinstance(parsed, ReplayInput)
        case = self.cases[parsed.replay_id]
        sample = (
            case.samples.get(self.name)
            if self.name in (*TOOLS[case.component], EXTRA[case.component])
            else None
        )
        return ToolResult(name=self.name, success=bool(sample), output=dict(sample or {}))


def replay_registry(cases: dict[ReplayId, Scenario]) -> ToolRegistry:
    registry = ToolRegistry()
    for names in TOOLS.values():
        for name in names:
            registry.register(ReplayTool(name, cases))
    for name in EXTRA.values():
        registry.register(ReplayTool(name, cases))
    return registry
