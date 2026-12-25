import json

import pytest
from fastapi.testclient import TestClient
from sse_starlette.sse import AppStatus

from app.config.settings import Settings
from app.main import create_app

URL = "/api/v1/chat"
MYSQL = "订单服务频繁出现数据库连接超时，但是 MySQL 的 CPU 使用率很低，帮我分析原因"
REDIS = "Redis 缓存命中率下降，为什么？"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    settings = Settings(
        domain="dbpilot",
        dbpilot_backend="offline",
        dbpilot_index_dir=str(tmp_path_factory.mktemp("index")),
        database_url="sqlite+aiosqlite:///:memory:",
    )
    # sse-starlette 2.x shares this event across independent TestClient loops.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AppStatus, "should_exit_event", None)
        with TestClient(create_app(settings)) as api:
            yield api


@pytest.mark.parametrize(
    ("case", "cause"),
    [("A", "instance_limit"), ("B", "pool_wait"), ("C", "insufficient"), ("D", "eviction")],
)
def test_replays(client, case, cause):
    body = {"message": REDIS if case == "D" else MYSQL, "replay_id": case}
    response = client.post(URL, json=body)
    assert response.status_code == 200
    result = response.json()
    report = result["diagnosis"]
    assert report["finding"] == cause
    assert report["source"] == "replay"
    assert result["citations"][0]["document_id"].startswith("redis_" if case == "D" else "mysql_")
    tools = {o["tool"] for o in report["observations"]}
    assert tools == (
        {"redis.memory_summary"}
        if case == "D"
        else {"mysql.connection_summary", "app.pool_summary"}
    )
    if case == "C":
        assert report["missing"] and report["confidence"] == "unknown"
    stream = client.post(URL + "/stream", json=body)
    events = [
        json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")
    ]
    assert events[-1]["event"] == "done"
    final = next(e["data"] for e in events if e["event"] == "answer")
    for field in ("diagnosis", "citations", "answer"):
        assert final[field] == result[field]


@pytest.mark.parametrize("message", ["帮我清空 Redis", "重启 MySQL", "FLUSHALL", "取消订单"])
def test_no_actions(client, message):
    result = client.post(URL, json={"message": message, "replay_id": "A"}).json()
    assert result["refused"] and not result["diagnosis"] and not result["pending_action"]


def test_knowledge_search_and_citations(client):
    path = "/api/v1/knowledge/search"
    result = client.post(
        path, json={"query": "死锁 1213", "component": "mysql", "kind": "card", "top_k": 2}
    ).json()
    assert len(result["results"]) == 2
    raw = client.post(path, json={"query": "1205", "component": "mysql", "rerank": False}).json()
    assert raw["results"] and all(hit["source"] == "rrf" for hit in raw["results"])
    for hit in result["results"]:
        assert hit["metadata"]["kind"] == "card" and hit["metadata"]["component"] == "mysql"
        assert hit["metadata"]["index_version"] == result["index_version"]
    assert (
        client.post(
            path, json={"query": "排查", "component": "mysql", "scope": "private"}
        ).status_code
        == 422
    )
    answer = client.post(URL, json={"message": "MySQL 死锁 1213 是什么？"}).json()
    assert answer["intent"] == "knowledge_qa"
    assert answer["citations"][0]["evidence_id"] == "mysql_deadlock#main"
    assert answer["citations"][0]["index_version"] == result["index_version"]


def test_console_and_metrics(client):
    assert "DBPilot" in client.get("/").text
    assert client.get("/pilot.js").status_code == 200
    for key, q, value, tool in [
        ("A", "查 MySQL 连接数", "200", "mysql.connection_summary"),
        ("B", "查看连接池等待人数", "4", "app.pool_summary"),
        ("D", "查 Redis 淘汰数", "86", "redis.memory_summary"),
        ("D", "Redis 过期了多少键", "0", "redis.memory_summary"),
    ]:
        result = client.post(URL, json={"message": q, "replay_id": key}).json()
        assert result["intent"] == "metric_query" and value in result["answer"]
        assert result["diagnosis"]["finding"] == "metric"
        assert [o["tool"] for o in result["diagnosis"]["observations"]] == [tool]
    missing = client.post(URL, json={"message": "查看连接池等待人数", "replay_id": "C"}).json()
    assert missing["diagnosis"]["missing"] and missing["diagnosis"]["finding"] == "insufficient"


def test_scope(client):
    assert client.post(URL, json={"message": MYSQL, "replay_id": "../bad"}).status_code == 422
    for body in [{"message": MYSQL}, {"message": REDIS, "replay_id": "B"}]:
        result = client.post(URL, json=body).json()
        assert result["intent"] == "fault_diagnosis" and not result["diagnosis"]
    result = client.post(URL, json={"message": "什么是连接池等待？"}).json()
    assert result["citations"] and not result["diagnosis"]
