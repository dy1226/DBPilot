import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sse_starlette.sse import AppStatus

from alembic import command
from alembic.config import Config
from app.config.settings import Settings
from app.core.time import utcnow
from app.infra.live import (
    CONNECTIONS,
    LATENCY,
    LOCKS,
    MEMORY,
    POOL,
    LiveProbes,
    Reset,
    delta,
    observed,
)
from app.main import create_app

URL = "/api/v1/chat"
TARGET = {"message": "MySQL 连接池等待", "target_id": "orders-lab"}
AUTH = {"Authorization": "Bearer " + "x" * 32}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(AppStatus, "should_exit_event", None)
    # Instant fake probes represent a one-second measurement window.
    monkeypatch.setattr("app.agents.dbpilot.graph.utcnow", lambda: utcnow() + timedelta(seconds=1))
    settings = Settings(
        domain="dbpilot",
        dbpilot_live=True,
        dbpilot_live_token="x" * 32,
        dbpilot_index_dir=str(tmp_path / "index"),
        database_url="sqlite+aiosqlite:///:memory:",
    )
    with TestClient(create_app(settings)) as c:
        yield c


def test_only_matching_metric_is_read(client, monkeypatch):
    calls = []

    async def read(self, name):
        calls.append(name)
        return observed(CONNECTIONS, connected=12)

    monkeypatch.setattr(LiveProbes, "read", read)
    for q in [
        "30分钟前 orders-lab 连接数多少",
        "过去半小时 MySQL 连接数多少",
        "清空 MySQL",
        "帮我重启 orders-lab",
        "查 MySQL prod-db 连接数",
        "如何重启 MySQL",
        "MySQL 和 Redis",
        "MySQL 锁等待数和 Redis 淘汰数",
        "查 MySQL 连接数和连接池等待人数",
        "查看 MySQL 30分钟 前连接数",
    ]:
        result = client.post(URL, json={**TARGET, "message": q}, headers=AUTH).json()
        assert not result["diagnosis"]
    assert not calls
    result = client.post(
        URL, json={**TARGET, "message": "查看 orders-lab 连接数"}, headers=AUTH
    ).json()
    assert calls == [CONNECTIONS] and result["diagnosis"]["finding"] == "metric"


def test_access_fail_closed(client, monkeypatch):
    async def no_requests(*args):
        pytest.fail("unexpected probe")

    monkeypatch.setattr(LiveProbes, "read", no_requests)
    for url in (URL, URL + "/stream"):
        assert client.post(url, json=TARGET).status_code == 401
        assert client.post(url, json={**TARGET, "replay_id": "A"}, headers=AUTH).status_code == 400
        assert (
            client.post(url, json={**TARGET, "target_id": "http://test"}, headers=AUTH).status_code
            == 422
        )
    for body in (
        {"message": "重启 MySQL"},
        {"message": "查看过去十分钟 MySQL 连接"},
        {"target_id": "cache-lab"},
    ):
        assert not client.post(URL, json={**TARGET, **body}, headers=AUTH).json()["diagnosis"]


def test_live_reports_and_stream(client, monkeypatch):
    async def probe(self, name):
        if name == POOL:
            return observed(POOL, active=2, limit=2, waiters=1)
        assert name == CONNECTIONS
        return observed(name, connected=3, limit=100, rejected_delta=0)

    monkeypatch.setattr(LiveProbes, "read", probe)
    stream = client.post(URL + "/stream", json=TARGET, headers=AUTH)
    events = [
        json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")
    ]
    response = next(e["data"] for e in events if e["event"] == "answer")
    report = response["diagnosis"]
    assert report["finding"] == "pool_wait" and report["source"] == "live"
    assert events[0]["run_id"] == report["run_id"]
    assert not report["replay_id"] and report["start"] <= report["end"]
    path = "/api/v1/diagnoses/" + report["run_id"]
    assert client.get(path).status_code == 401
    saved = client.get(path, headers=AUTH).json()
    assert saved["status"] == "completed" and saved["citations"] == response["citations"]
    assert {o["tool"] for o in saved["diagnosis"]["observations"]} == {CONNECTIONS, POOL}


@pytest.mark.parametrize(
    ("query", "target", "tool", "values", "finding"),
    [
        ("MySQL 锁等待", "orders-lab", LOCKS, {"wait_edges": 2, "blockers": 1}, "lock_wait"),
        (
            "Redis 缓存命中率下降",
            "cache-lab",
            MEMORY,
            {"evicted_delta": 0, "expired_delta": 2},
            "expiration",
        ),
        ("Redis 慢日志", "cache-lab", LATENCY, {"entries": 2, "max_us": 11000}, "slow_commands"),
    ],
)
def test_routing(client, monkeypatch, query, target, tool, values, finding):
    async def probe(self, name):
        assert name == tool
        return observed(name, **values)

    monkeypatch.setattr(LiveProbes, "read", probe)
    r = client.post(URL, json={"message": query, "target_id": target}, headers=AUTH).json()
    assert r["diagnosis"]["finding"] == finding


def test_failure_is_partial(client, monkeypatch):
    async def fail(self, name):
        raise OSError("PRIVATE_DB_MESSAGE")

    async def pool(self):
        return observed(POOL, active=2, limit=2, waiters=1)

    monkeypatch.setattr(LiveProbes, "mysql", fail)
    monkeypatch.setattr(LiveProbes, "pool", pool)
    r = client.post(URL, json=TARGET, headers=AUTH)
    assert "PRIVATE_DB_MESSAGE" not in r.text
    report = r.json()["diagnosis"]
    assert report["finding"] == "insufficient" and report["missing"]
    assert (
        client.get("/api/v1/diagnoses/" + report["run_id"], headers=AUTH).json()["status"]
        == "partial"
    )


async def test_resets_and_denials(monkeypatch):
    with pytest.raises(Reset):
        delta(10, 1)
    assert delta(1, 10) == 9

    async def reset(self, name):
        raise Reset

    monkeypatch.setattr(LiveProbes, "redis", reset)
    probes = LiveProbes(Settings(dbpilot_mysql_password=""))
    assert (await probes.read(MEMORY)).status == "stale"
    assert (await probes.read(CONNECTIONS)).status == "denied"


def test_migration(tmp_path: Path):
    config = Config()
    config.set_main_option("script_location", "alembic")
    url = f"sqlite:///{(tmp_path/'migration.db').as_posix()}"
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "0002")
    db = create_engine(url)
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO products (sku,name,category,price_cents,inventory) VALUES ('test','demo','lab',1,1)"
            )
        )
    command.upgrade(config, "head")
    assert {"observations", "diagnosis_runs"} <= set(inspect(db).get_table_names())
    command.downgrade(config, "0002")
    assert "diagnosis_runs" not in inspect(db).get_table_names()
    with db.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM products")) == 1
    db.dispose()
