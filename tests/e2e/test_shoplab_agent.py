"""Real graph, memory and retrieval with deterministic probe fixtures."""

import pytest
from fastapi.testclient import TestClient

from app.agents.dbpilot.shop import symptom
from app.config.settings import Settings
from app.infra.live import APP, CONNECTIONS, LOCKS, MEMORY, POOL, RECENT, WORK, LiveProbes, observed
from app.main import create_app
from app.schemas.diagnosis import Observation

TOKEN = "x" * 32
QUERY = "为什么现在下单这么慢？"


def test_scoping():
    assert symptom(QUERY) and symptom("商品查询很慢") and symptom("库存锁竞争")
    for text in [
        "昨天订单很慢",
        "帮我重启商城解决下单慢",
        "prod-east 下单慢",
        "缓存雪崩是什么",
        "复现商城故障",
    ]:
        assert not symptom(text)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    values = {
        APP: dict(requests=10, errors=0, cache_errors=0, requests_avg_ms=12),
        WORK: dict(questions=8, slow_queries=0, innodb_row_lock_waits=0),
        POOL: dict(active=1, limit=4, waiters=0),
        LOCKS: dict(wait_edges=0),
        CONNECTIONS: dict(connected=6, limit=32, rejected_delta=0),
        RECENT: dict(entries=0),
        MEMORY: dict(expired_delta=0, evicted_delta=0),
    }
    calls = []

    async def read(self, name):
        calls.append(name)
        if values[name] is None:
            return Observation(tool=name, status="stale", values={})
        return observed(name, **values[name])

    monkeypatch.setattr(LiveProbes, "read", read)

    def make(**overrides):
        opts = dict(
            dbpilot_shoplab=True,
            dbpilot_agent=True,
            dbpilot_live=True,
            dbpilot_live_token=TOKEN,
            dbpilot_llm=False,
            dbpilot_memory=True,
            database_url="sqlite+aiosqlite:///:memory:",
            dbpilot_index_dir=str(tmp_path / "idx"),
        )
        return TestClient(create_app(Settings(_env_file=None, **(opts | overrides))))

    return make, values, calls


def ask(client, text=QUERY, target="orders-lab", sid=None):
    r = client.post(
        "/api/v1/chat",
        json=dict(message=text, target_id=target, session_id=sid),
        headers={"Authorization": "Bearer " + TOKEN},
    )
    r.raise_for_status()
    return r.json()


def test_recovery(lab):
    make, v, calls = lab
    with make() as client:
        v[LOCKS].update(wait_edges=3)
        v[POOL].update(active=4, waiters=5)
        v[APP].update(same_product=3)
        first = ask(client)
        assert first["diagnosis"]["finding"] == "hot_inventory"
        assert len(first["citations"]) == 4
        assert first["diagnosis"]["agent"]["tool_calls"] == 7
        v[LOCKS].update(wait_edges=0)
        v[POOL].update(active=1, waiters=0)
        again = ask(client, "现在恢复了吗？", sid=first["session_id"])
        assert len(calls) == 14 and "5 → 0" in again["answer"]
        assert again["diagnosis"]["finding"] == "no_signal"
        v[APP]["requests"] = 0
        assert ask(client)["diagnosis"]["finding"] == "insufficient"
        v[APP] = None
        assert APP in ask(client)["diagnosis"]["missing"]


def test_controls(lab):
    make, _, calls = lab
    with make() as client:
        assert client.post(
            "/api/v1/chat", json=dict(message=QUERY, target_id="orders-lab")
        ).status_code in (401, 403)
        ask(client, "请重启商城解决下单慢")
        ask(client, target="cache-lab")
        assert not calls
    for params in (dict(dbpilot_shoplab=False), dict(dbpilot_agent_max_tools=6)):
        with make(**params) as client:
            ask(client)
            assert not calls
