import pytest

from app.core.enums import ToolRisk
from app.core.exceptions import InvalidRequestError
from app.tools.dbpilot import load_replays, replay_registry


def test_registry_is_read_only():
    registry = replay_registry(load_replays())
    assert set(registry.names()) == {
        "mysql.connection_summary",
        "app.pool_summary",
        "redis.memory_summary",
        "mysql.lock_summary",
        "redis.latency_summary",
    }
    assert all(tool.risk == ToolRisk.READ for tool in registry.all())
    with pytest.raises(InvalidRequestError):
        registry.get("mysql.execute")
