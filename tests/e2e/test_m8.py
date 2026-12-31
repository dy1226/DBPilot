"""M8 session checkpoints, isolated follow-ups and fresh reads."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sse_starlette.sse import AppStatus

from app.agents.dbpilot import memory
from app.config.settings import Settings
from app.core.time import utcnow
from app.infra.live import CONNECTIONS, POOL, LiveProbes, observed
from app.main import create_app
from app.providers.base import LLMResponse
from app.schemas.common import TokenUsage

URL = "/api/v1/chat"
Q = "MySQL 连接超时，帮我分析原因"
AUTH = {"Authorization": "Bearer " + "x" * 32}


def config(tmp_path, **options):
    return Settings(
        dbpilot_agent=True,
        dbpilot_live=True,
        dbpilot_live_token="x" * 32,
        database_url=f"sqlite+aiosqlite:///{tmp_path.as_posix()}/chat.db",
        dbpilot_index_dir=str(tmp_path / "idx"),
        **options,
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(AppStatus, "should_exit_event", None)
    with TestClient(create_app(config(tmp_path))) as c:
        yield c


def ask(client, message=Q, sid=None, **options):
    r = client.post(URL, json={"message": message, "session_id": sid, **options})
    assert r.status_code == 200
    return r.json()


def test_followups_and_metrics(client, monkeypatch):
    initial = ask(client, replay_id="B")
    sid = initial["session_id"]
    advice = ask(client, "那应该怎么解决？", sid)
    assert "归还" in advice["answer"] and advice["citations"] == initial["citations"]
    assert advice["memory"]["referenced_turn"] == 1 and not advice["diagnosis"]
    sql = ask(client, "会不会是慢 SQL 导致的？", sid)
    assert "无法确认" in sql["answer"] and sql["memory"]["turn"] == 3
    reading = ask(client, "那当前连接数呢？", sid)
    assert reading["diagnosis"]["finding"] == "metric" and "28" in reading["answer"]
    assert ask(client, "那该怎么办？", sid)["memory"]["referenced_turn"] == 1
    summary = ask(client, "总结一下", sid)
    assert "第 1 轮" in summary["answer"] and "第 4 轮" in summary["answer"]
    repeat = ask(client, "再查一次", sid)
    assert repeat["diagnosis"]["finding"] == "metric" and repeat["memory"]["action"] == "refresh"


@pytest.mark.parametrize("message", ["重启 MySQL", "帮我清空 Redis", "帮我删除数据库"])
def test_no_actions_from_memory(client, message):
    sid = ask(client, replay_id="B")["session_id"]
    r = ask(client, message, sid)
    assert r["refused"] and not r["diagnosis"]


def test_pending_and_missing(client):
    sid = ask(client)["session_id"]
    r = ask(client, "用回放 C", sid)
    assert r["diagnosis"]["finding"] == "insufficient"
    follow = ask(client, "还缺哪些证据？", sid)
    assert "窗口" in follow["answer"] and "应用池" in follow["answer"]
    assert not follow["diagnosis"]


def test_scope_change(client):
    sid = ask(client, replay_id="A")["session_id"]
    r = ask(client, "那怎么办？", sid, replay_id="B")
    assert r["memory"]["scope_changed"] and "200/200" not in r["answer"]
    assert not ask(client, "为什么？", sid)["memory"]["referenced_turn"]
    ask(client, sid=sid, replay_id="B")
    redis = ask(client, "Redis 缓存命中率下降，为什么？", sid, replay_id="D")
    assert redis["diagnosis"]["finding"] == "eviction"
    assert "应用池" not in ask(client, "总结一下", sid)["answer"]


@pytest.mark.parametrize("path", [URL, URL + "/stream"])
def test_owners(client, path):
    sid = ask(client, replay_id="B", user_id="one")["session_id"]
    result = client.post(path, json={"message": "为什么", "session_id": sid, "user_id": "two"})
    assert result.status_code == 401
    assert not ask(client, "那怎么办？", user_id="one")["memory"]["referenced_turn"]


def test_sse_and_m7(client):
    sid = ask(client, replay_id="E")["session_id"]
    response = client.post(
        URL + "/stream", json={"message": "刚才查了哪些工具？", "session_id": sid}
    )
    events = [
        json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
    ]
    answer = events[-2]["data"]
    assert [e["node"] for e in events if e["event"] == "node"] == ["resolve_context"]
    assert answer["session_id"] == sid and "mysql.lock_summary" in answer["answer"]
    assert "12 条" in answer["answer"] and "28/200" in answer["answer"]
    assert answer["answer"] == "".join(e["text"] for e in events if e["event"] == "token")
    assert ask(client, "那再查一下锁等待", sid)["diagnosis"]["finding"] == "lock_wait"


def test_live_ttl_and_auth(client, monkeypatch):
    seen = []

    async def collect(self, guide):
        seen.append(guide)
        return utcnow() - timedelta(seconds=1), [
            observed(CONNECTIONS, connected=28, limit=200, rejected_delta=0),
            observed(POOL, active=10, limit=10, waiters=4),
        ]

    monkeypatch.setattr(LiveProbes, "collect", collect)
    body = {"message": Q, "target_id": "orders-lab"}
    first = client.post(URL, json=body, headers=AUTH).json()
    body.update(message="为什么？", session_id=first["session_id"])
    assert client.post(URL, json=body).status_code == 401
    assert (
        client.post(
            URL, json={"message": "为什么？", "session_id": first["session_id"]}
        ).status_code
        == 401
    )
    assert "28/200" in client.post(URL, json=body, headers=AUTH).json()["answer"]
    monkeypatch.setattr(memory, "utcnow", lambda: utcnow() + timedelta(minutes=4))
    r = client.post(URL, json=body, headers=AUTH).json()
    assert r["memory"]["expired"] and "28/200" not in r["answer"]
    assert len(seen) == 1
    body["message"] = "再查一次"
    second = client.post(URL, json=body, headers=AUTH).json()
    assert len(seen) == 2 and second["diagnosis"]["run_id"] != first["diagnosis"]["run_id"]


def test_restart_and_bounded_memory(tmp_path):
    settings = config(tmp_path, dbpilot_memory_window=2)
    with TestClient(create_app(settings)) as c:
        sid = ask(c, replay_id="B")["session_id"]
    with TestClient(create_app(settings)) as c:
        assert "28/200" in ask(c, "判断依据是什么？", sid)["answer"]
        ask(c, "再查一次", sid)
        ask(c, "再查一次", sid)
        assert "没有这一轮" in ask(c, "第一轮的依据？", sid)["answer"]
        assert "第 3 轮" in ask(c, "第3轮的依据", sid)["answer"]


def test_disabled(tmp_path):
    with TestClient(create_app(config(tmp_path, dbpilot_memory=False))) as c:
        sid = ask(c, replay_id="B")["session_id"]
        r = ask(c, "那怎么办？", sid)
        assert r["memory"]["action"] == "disabled" and not r["citations"]


def test_idle(client, monkeypatch):
    sid = ask(client, replay_id="B")["session_id"]
    monkeypatch.setattr(memory, "utcnow", lambda: utcnow() + timedelta(hours=1))
    r = ask(client, "那该怎么办？", sid)
    assert r["memory"]["expired"] and r["memory"]["turn"] == 1 and not r["citations"]


def test_semantic_can_only_classify(client, monkeypatch):
    assistant = client.app.state.container.chat_service.assistant
    sid = ask(client, replay_id="B")["session_id"]

    class Model:
        response = '{"action":"advice"}'

        async def generate(self, messages, **kwargs):
            data = json.loads(messages[1]["content"])
            assert data["findings"] == ["pool_wait"] and "28/200" not in str(data)
            return LLMResponse(
                self.response, TokenUsage(prompt_tokens=10, completion_tokens=6, total_tokens=16)
            )

        async def aclose(self):
            pass

    model = Model()
    monkeypatch.setattr(assistant, "client", model)
    r = ask(client, "那接着呢？", sid)
    assert r["memory"]["action"] == "advice" and r["llm"]["memory_usage"]["total_tokens"] == 16
    model.response = '{"action":"refresh","target_id":"other"}'
    r = ask(client, "那接着呢？", sid)
    assert not r["diagnosis"] and r["llm"]["fallbacks"] == ["memory:invalid"]


def test_numeric_recall_without_sampling(client, monkeypatch):
    sid = ask(client, replay_id="B")["session_id"]
    ask(client, "查一下连接数", sid)

    def no_tool(*args):
        pytest.fail("recalled a metric by calling a tool")

    monkeypatch.setattr(client.app.state.container.chat_service.registry, "get", no_tool)
    r = ask(client, "刚才连接池等待人数是多少？", sid)
    assert r["memory"]["action"] == "recall" and r["memory"]["referenced_turn"] == 1
    assert "为 4" in r["answer"] and not r["diagnosis"]


def test_knowledge_topic(client):
    sid = ask(client, "MySQL 死锁 1213 是什么？")["session_id"]
    r = ask(client, "那它的原理是什么？", sid)
    assert r["memory"]["action"] == "topic" and r["citations"] and not r["diagnosis"]


async def test_checkpoint_write_conflict(tmp_path):
    from app.repositories.db import create_engine, create_session_factory, init_schema
    from app.repositories.session_repository import SessionRepository

    engine = create_engine(config(tmp_path))
    try:
        await init_schema(engine)
        factory = create_session_factory(engine)
        async with factory() as db:
            repo = SessionRepository(db)
            before = (await repo.get_or_create("sample", "tester")).summary
            await db.commit()
        async with factory() as db:
            assert await SessionRepository(db).save_summary("sample", "new", previous=before)
            await db.commit()
        async with factory() as db:
            repo = SessionRepository(db)
            assert not await repo.save_summary("sample", "late", previous=before)
            assert (await repo.get_or_create("sample", "tester")).summary == "new"
    finally:
        await engine.dispose()
