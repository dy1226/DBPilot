"""M7 integration tests: real graph and provider protocol, no external calls."""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sse_starlette.sse import AppStatus

from app.config.settings import Settings
from app.core.time import utcnow
from app.infra.live import CONNECTIONS, LOCKS, POOL, LiveProbes, observed
from app.main import create_app
from app.providers.deepseek import DeepSeekProvider

URL = "/api/v1/chat"
MYSQL = "MySQL 连接超时，先排查连接池，再看其他原因。"
REDIS = "Redis 命中率下降且变慢，请先排查淘汰再分析延迟。"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    calls = []
    replies = []

    async def handle(request):
        body = json.loads(request.content)
        calls.append(body)
        if body.get("stream"):
            if replies and replies[0] == "valid":
                replies.pop(0)
                data = json.loads(body["messages"][1]["content"])
                ref = next(iter(data["references"]))
                sections = [
                    dict(finding=data["finding"], evidence_id=ref, text=t)
                    for t in ("仅凭慢日志无法判定此次延迟原因。", "可以核对命令类别和数据规模。")
                ]
                content = "\n".join(json.dumps(s) for s in sections)
                frame = {
                    "choices": [{"delta": {"content": content}}],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 5},
                }
                return httpx.Response(
                    200, text="data: " + json.dumps(frame) + "\n\ndata: [DONE]\n\n"
                )
            return httpx.Response(503)
        assert "tools" in body
        reply = replies.pop(0)
        if reply == "timeout":
            await asyncio.sleep(1)
        if reply == "down":
            return httpx.Response(503)
        fn = reply if isinstance(reply, dict) else {"name": reply, "arguments": "{}"}
        choice = {
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{"type": "function", "function": fn}]},
        }
        return httpx.Response(
            200, json={"choices": [choice], "usage": {"prompt_tokens": 6, "completion_tokens": 4}}
        )

    class Provider(DeepSeekProvider):
        def __init__(self, settings):
            super().__init__(
                settings,
                httpx.AsyncClient(
                    base_url="https://mock.invalid/v1", transport=httpx.MockTransport(handle)
                ),
            )
            self._owns_client = True

    monkeypatch.setattr(AppStatus, "should_exit_event", None)
    monkeypatch.setattr("app.agents.dbpilot.assistant.DeepSeekProvider", Provider)
    config = Settings(
        dbpilot_agent=True,
        dbpilot_llm=True,
        llm_max_retries=1,
        deepseek_api_key="dummy",
        dbpilot_live=True,
        dbpilot_live_token="x" * 32,
        dbpilot_index_dir=str(tmp_path / "idx"),
        database_url="sqlite+aiosqlite:///:memory:",
    )
    with TestClient(create_app(config)) as client:
        yield client, config, calls, replies


def ask(client, k="E", message=MYSQL):
    response = client.post(URL, json={"message": message, "replay_id": k})
    assert response.status_code == 200
    return response.json()


def test_sse_feedback(lab):
    client, _, calls, replies = lab
    replies.extend(["mysql_connections", "mysql_locks"])
    res = client.post(URL + "/stream", json={"message": MYSQL, "replay_id": "E"})
    events = [json.loads(line[5:]) for line in res.text.splitlines() if line.startswith("data:")]
    result = events[-2]["data"]
    assert "".join(e["text"] for e in events if e["event"] == "token") == result["answer"]
    assert [e["check"]["finding"] for e in events if e.get("check")] == ["no_signal", "lock_wait"]
    assert [e["round"] for e in events if e.get("guide")] == [1, 2]
    assert {t["function"]["name"] for t in calls[1]["tools"]} == {"mysql_locks", "finish"}
    prev = json.loads(calls[1]["messages"][1]["content"])
    assert prev["observations"][0]["values"]["connected"] == 28
    assert result["llm"]["planning_usage"]["total_tokens"] == 20
    assert result["token_usage"]["total_tokens"] == 20
    assert result["llm"]["fallbacks"] == ["report:provider"]
    d = result["diagnosis"]
    assert d["agent"]["stop"] == "evidence" and d["agent"]["tool_calls"] == 3
    assert {c["document_id"] for c in result["citations"]} == {"mysql_connections", "mysql_locks"}
    assert all(s["selected_by"] == "model" for s in d["agent"]["steps"])
    assert len(d["observations"]) == 3


def test_matching_report_references(lab):
    client, _, calls, replies = lab
    replies.extend(["redis_memory", "redis_latency", "valid"])
    result = ask(client, "F", REDIS)
    assert result["llm"]["report"] == "llm" and result["token_usage"]["total_tokens"] == 34
    assert "命令类别" in result["answer"]
    refs = json.loads(calls[-1]["messages"][1]["content"])["references"]
    assert all(k.startswith("redis_latency#") for k in refs)


def test_missing_sop_blocks_probes(lab, monkeypatch):
    client, config, calls, _ = lab
    config.dbpilot_agent_max_plans = 0

    async def no_sop(*args, **kwargs):
        return []

    def no_probe(*args, **kwargs):
        pytest.fail("unexpected check")

    container = client.app.state.container
    monkeypatch.setattr(container.reranker, "rerank", no_sop)
    monkeypatch.setattr(container.chat_service.registry, "get", no_probe)
    result = ask(client)
    assert "未找到匹配手册" in result["answer"] and not calls


def test_plan_cap_and_no_repeated_tools(lab):
    client, config, calls, replies = lab
    config.dbpilot_agent_max_plans = 1
    replies.append("mysql_connections")
    r = ask(client)
    assert [s["selected_by"] for s in r["diagnosis"]["agent"]["steps"]] == ["model", "rules"]
    assert r["llm"]["planning_usage"]["total_tokens"] == 10
    assert len(calls) == 2


def test_early_exit(lab):
    client, _, calls, replies = lab
    replies.append("mysql_locks")
    result = ask(client)
    assert result["diagnosis"]["agent"]["tool_calls"] == 1
    assert result["diagnosis"]["finding"] == "lock_wait"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "bad",
    [
        "mysql_connections",
        "redis_memory",
        "unknown",
        "down",
        {"name": "mysql_locks", "arguments": '{"target":"other"}'},
    ],
)
def test_repeated_out_of_scope_and_provider_fallback(lab, bad):
    client, _, calls, replies = lab
    replies.extend(["mysql_connections", bad])
    result = ask(client)
    assert result["llm"]["fallbacks"][0].startswith("plan:")
    trace = result["diagnosis"]["agent"]
    assert trace["steps"][1]["selected_by"] == "fallback"
    assert [s["guide"] for s in trace["steps"]] == ["mysql_connections", "mysql_locks"]
    assert len(calls) == 3


def test_finish(lab):
    client, _, calls, replies = lab
    replies.extend(["mysql_connections", "finish"])
    d = ask(client)["diagnosis"]
    assert d["agent"]["stop"] == "model_stop" and d["finding"] == "no_signal"
    assert len(calls) == 2 and len(d["observations"]) == 2


@pytest.mark.parametrize(
    ("option", "limit", "stop"), [("max_rounds", 1, "round_limit"), ("max_tools", 2, "tool_limit")]
)
def test_budget(lab, option, limit, stop):
    client, config, calls, _ = lab
    config.dbpilot_agent_max_plans = 0
    setattr(config, "dbpilot_agent_" + option, limit)
    d = ask(client)["diagnosis"]
    assert d["agent"]["stop"] == stop
    assert d["agent"]["tool_calls"] == 2 and not calls


def test_deadline(lab):
    client, config, calls, replies = lab
    config.dbpilot_agent_timeout = 0.1
    replies.append("timeout")
    result = ask(client)
    assert result["diagnosis"] is None and "时间预算" in result["answer"]
    assert result["llm"]["fallbacks"] == ["plan:timeout"]
    assert len(calls) == 1


def test_no_partial_pair(lab):
    client, config, calls, _ = lab
    config.dbpilot_agent_max_tools = 1
    r = ask(client)
    assert r["diagnosis"] is None and "额度不足" in r["answer"] and not calls


def test_live_local_and_saved(lab, monkeypatch):
    client, _, calls, _ = lab
    seen = []

    async def collect(self, guide):
        seen.append(guide)
        obs = (
            [observed(LOCKS, wait_edges=4, blockers=2)]
            if guide == "mysql_locks"
            else [
                observed(CONNECTIONS, connected=1, limit=20, rejected_delta=0),
                observed(POOL, active=1, limit=10, waiters=0),
            ]
        )
        return utcnow() - timedelta(seconds=1), obs

    monkeypatch.setattr(LiveProbes, "collect", collect)
    body = {"message": MYSQL, "target_id": "orders-lab"}
    headers = {"Authorization": "Bearer " + "x" * 32}
    assert client.post(URL, json=body).status_code == 401
    assert not seen
    d = client.post(URL, json=body, headers=headers).json()["diagnosis"]
    assert seen == ["mysql_connections", "mysql_locks"] and not calls
    saved = client.get("/api/v1/diagnoses/" + d["run_id"], headers=headers).json()["diagnosis"]
    assert saved["agent"] == d["agent"] and len(saved["observations"]) == 3


def test_original_boundaries(lab):
    client, _, calls, _ = lab
    for q in ("立即重启 MySQL", "查昨天的 MySQL 连接数", "帮我分析 Redis 命中率下降"):
        assert ask(client, "E", q)["diagnosis"] is None
    assert ask(client, "E", "查 MySQL 连接数")["diagnosis"]["finding"] == "metric"
    assert not calls


def test_redis_and_local_only(tmp_path):
    with TestClient(
        create_app(
            Settings(
                dbpilot_agent=True,
                dbpilot_index_dir=str(tmp_path),
                database_url="sqlite+aiosqlite:///:memory:",
            )
        )
    ) as c:
        r = ask(c, "F", REDIS)
        assert r["diagnosis"]["finding"] == "slow_commands"
        assert r["diagnosis"]["agent"]["tool_calls"] == 2
        assert r["llm"]["calls"] == 0
        assert ask(c, "B")["diagnosis"]["finding"] == "pool_wait"
