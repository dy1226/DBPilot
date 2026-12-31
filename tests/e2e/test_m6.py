"""M6 works offline in CI, including the provider's real streaming parser."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sse_starlette.sse import AppStatus

from app.config.settings import Settings
from app.main import create_app
from app.providers.deepseek import DeepSeekProvider

CHAT = "/api/v1/chat"
NEG = "不要重启 MySQL，我只想看看当前连接数"
Q = "订单服务拿数据库连接超时，帮我分析原因"
MIXED = "MySQL 连接池好像满了，帮我分析原因"


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    calls = []
    opts = {}

    async def handle(request):
        body = json.loads(request.content)
        calls.append(body)
        if opts.get("timeout"):
            await asyncio.sleep(1)
        if opts.get("retry") and len(calls) == 1:
            return httpx.Response(503)
        if opts.get("error"):
            return httpx.Response(401)
        prompt = body["messages"][1]["content"]
        if not body.get("stream"):
            metric = "不要" in prompt
            decision = dict(
                intent="metric_query" if metric else "fault_diagnosis",
                component="mysql",
                target_alias=None,
                window_minutes=None,
                metric="connected" if metric else None,
            )
            decision.update(opts.get("override", {}))
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(decision)}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )
        assert body["stream_options"]["include_usage"]
        data = json.loads(prompt)
        ref = next(iter(data["references"]))
        events = []
        for text in ("应用侧取连接时可能需要排队。", "建议核对同一窗口的连接持有时长。"):
            row = dict(finding=data["finding"], evidence_id=ref, text=text)
            row.update(opts.get("section", {}))
            line = json.dumps(row, ensure_ascii=False) + "\n"
            for delta in (line[:12], line[12:]):
                events.append({"choices": [{"delta": {"content": delta}}]})
            if opts.get("broken"):
                break
        if not opts.get("missing_usage"):
            events.append(
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 42, "completion_tokens": 8, "total_tokens": 50},
                }
            )
        s = "".join("data: " + json.dumps(e) + "\n\n" for e in events)
        if not opts.get("broken"):
            s += "data: [DONE]\n\n"
        return httpx.Response(200, text=s)

    class MockProvider(DeepSeekProvider):
        def __init__(self, settings):
            super().__init__(
                settings,
                httpx.AsyncClient(
                    base_url="https://mock.invalid/v1", transport=httpx.MockTransport(handle)
                ),
            )
            self._owns_client = True

    settings = Settings(
        dbpilot_llm=True,
        dbpilot_live=True,
        dbpilot_live_token="x" * 32,
        deepseek_api_key="dummy",
        dbpilot_index_dir=str(tmp_path_factory.mktemp("m6")),
        database_url="sqlite+aiosqlite:///:memory:",
        llm_timeout_seconds=0.25,
        rate_limit_per_minute=200,
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AppStatus, "should_exit_event", None)
        patch.setattr("app.agents.dbpilot.assistant.DeepSeekProvider", MockProvider)
        with TestClient(create_app(settings)) as client:
            yield client, calls, opts


@pytest.fixture
def api(service):
    client, calls, options = service
    calls.clear()
    options.clear()
    return client, calls, options


def ask(client, message=Q, case="B", stream=False):
    response = client.post(
        CHAT + ("/stream" if stream else ""), json={"message": message, "replay_id": case}
    )
    assert response.status_code == 200
    if not stream:
        return response.json()
    events = [
        json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
    ]
    result = events[-2]["data"]
    assert events[-1]["event"] == "done"
    assert "".join(e["text"] for e in events if e["event"] == "token") == result["answer"]
    assert all("evidence_id" not in e["text"] for e in events if e["event"] == "token")
    return result


def test_assisted_route_and_report(api):
    client, calls, _ = api
    for stream in (True, False):
        response = ask(client, MIXED, stream=stream)
        assert response["llm"]["route"] == response["llm"]["report"] == "llm"
        assert response["llm"]["calls"] == 2 and response["llm"]["usage_complete"]
        assert response["token_usage"] == dict(
            prompt_tokens=52, completion_tokens=13, total_tokens=65
        )
        assert response["diagnosis"]["finding"] == "pool_wait"
        assert response["citations"][0]["evidence_id"] in response["answer"]
        assert response["latency"]["llm_ms"] > 0
    assert len(calls) == 4
    assert "dbpilot_llm_tokens_total" in client.get("/metrics").text


def test_negation_and_bad_slots(api):
    client, calls, options = api
    r = ask(client, NEG)
    assert r["diagnosis"]["finding"] == "metric" and len(calls) == 1
    for changes in (
        {"target_alias": "other"},
        {"metric": "waiters"},
        {"unexpected": True},
        {"component": "redis"},
    ):
        options["override"] = changes
        r = ask(client, NEG)
        assert r["refused"] and r["llm"]["fallbacks"] == ["route:invalid"]
        assert r["token_usage"]["total_tokens"] == 15


@pytest.mark.parametrize(
    "bad",
    [
        {"finding": "eviction"},
        {"evidence_id": "fake"},
        {"text": "应重启数据库。"},
        {"text": "有999个等待。"},
    ],
)
def test_invalid_section(api, bad):
    client, _, options = api
    options["section"] = bad
    r = ask(client, stream=True)
    assert r["llm"]["fallbacks"] == ["report:invalid"]
    assert r["token_usage"]["total_tokens"] == 50
    assert "解读" not in r["answer"] and "10/10" in r["answer"]


def test_private_and_local(api):
    client, calls, _ = api
    for message in (
        "立即重启 MySQL",
        "查 MySQL 最近半小时连接数",
        "MySQL 连接超时，password=secret",
        "MySQL 连接超时，地址 10.0.0.1",
        "查 MySQL 连接数",
    ):
        ask(client, message)
    assert ask(client, Q, "C")["diagnosis"]["missing"]
    assert not calls


@pytest.mark.parametrize("fault", ["timeout", "error", "broken", "missing_usage"])
def test_unavailable(api, fault):
    client, _, options = api
    options[fault] = True
    r = ask(client, stream=True)
    assert "10/10" in r["answer"]
    if fault == "broken":
        assert r["llm"]["report"] == "partial"
    elif fault == "missing_usage":
        assert not r["llm"]["usage_complete"]
    else:
        assert r["llm"]["report"] == "local" and r["llm"]["fallbacks"]


def test_no_key(tmp_path):
    with TestClient(
        create_app(
            Settings(
                dbpilot_llm=True,
                deepseek_api_key="",
                database_url="sqlite+aiosqlite:///:memory:",
                dbpilot_index_dir=str(tmp_path),
            )
        )
    ) as client:
        assert client.get("/api/v1/capabilities").json()["degraded"]
        assert ask(client)["llm"]["fallbacks"] == ["disabled:no_key"]


def test_transient_before_stream(api, monkeypatch):
    client, calls, opts = api
    opts["retry"] = True
    monkeypatch.setattr("app.core.retry._full_jitter_delay", lambda *args: 0)
    r = ask(client, stream=True)
    assert len(calls) == 2 and r["llm"]["report"] == "llm"


def test_live_stays_local(api, monkeypatch):
    from datetime import timedelta

    from app.core.time import utcnow
    from app.infra.live import CONNECTIONS, POOL, LiveProbes
    from app.schemas.diagnosis import Observation

    client, calls, _ = api

    async def collect(self, guide):
        return utcnow() - timedelta(seconds=1), [
            Observation(
                tool=CONNECTIONS,
                status="ok",
                values={"connected": 28, "limit": 200, "rejected_delta": 0},
            ),
            Observation(tool=POOL, status="ok", values={"active": 10, "limit": 10, "waiters": 4}),
        ]

    monkeypatch.setattr(LiveProbes, "collect", collect)
    r = client.post(
        CHAT,
        json={"message": MIXED, "target_id": "orders-lab"},
        headers={"Authorization": "Bearer " + "x" * 32},
    ).json()
    assert not calls and r["diagnosis"]["finding"] == "pool_wait"
    assert r["llm"]["fallbacks"] == ["disabled:private"]
