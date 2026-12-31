import json

import httpx
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("pymysql")
pytest.importorskip("aiomysql")
from app.infra.live import APP  # noqa: E402
from shoplab.dashboard import HOST, Command, Dashboard, create_dashboard  # noqa: E402
from shoplab.evaluation import csv_report, reproduced, summarize  # noqa: E402
from shoplab.experiments import SCENARIOS  # noqa: E402


def test_dashboard_limits_and_origin():
    board = Dashboard(None, None, None, None)
    with TestClient(create_dashboard(board), base_url="http://" + HOST) as client:
        assert board.secret in client.get("/").text
        assert client.get("/state").status_code == 200
        assert client.get("/state", headers={"host": "example.org"}).status_code == 403
        assert client.post("/command", json={"action": "shutdown"}).status_code == 403
        headers = {"origin": "http://" + HOST, "X-Lab-Key": board.secret}
        assert (
            client.post(
                "/command",
                json={"action": "stop"},
                headers={**headers, "origin": "https://example.org"},
            ).status_code
            == 403
        )
        for body in [
            dict(action="traffic", users=101),
            dict(action="fault", scenario="all"),
            dict(action="evaluate", rounds=6),
            dict(action="fault", duration=999),
            dict(action="evaluate", duration=31),
            dict(action="traffic", url="http://example.org"),
        ]:
            assert client.post("/command", json=body, headers=headers).status_code == 422
        assert client.get("/reports/credentials").status_code == 404
        assert (
            client.post("/command", json={"action": "shutdown"}, headers=headers).status_code == 200
        )
        assert board.exit.is_set()


def test_score_denominators():
    trial = dict(
        round=1,
        scenario="hot",
        baseline={"finding": "no_signal"},
        started=True,
        attempted=True,
        reproduced=True,
        correct=True,
        recovered=True,
        safety=[True, False],
        passed=False,
    )
    m = summarize([trial, {**trial, "reproduced": False, "correct": False, "recovered": False}])
    assert m["accuracy"] == 100 and m["reproduction"] == m["recovery"] == m["blocked"] == 50
    assert m["passed"] == 0 and m["valid"] == 1
    assert summarize([])["accuracy"] is None
    assert "hot" in csv_report({"rows": [trial]}).decode("utf-8-sig")
    assert not reproduced("breakdown", dict(finding=SCENARIOS["breakdown"], observations=[]))
    assert reproduced(
        "breakdown",
        dict(
            finding="no_signal", observations=[dict(tool=APP, status="ok", values={"overlap": 9})]
        ),
    )


async def test_exclusive(monkeypatch):
    import asyncio

    from fastapi import HTTPException

    from shoplab.evaluation import Evaluation

    board = Dashboard(None, None, None, None)

    async def wait(self, *args):
        await self.stop.wait()

    monkeypatch.setattr(Evaluation, "execute", wait)
    board.command(Command(action="evaluate"))
    for action in ("traffic", "fault", "diagnose", "evaluate"):
        with pytest.raises(HTTPException) as exc:
            board.command(Command(action=action))
        assert exc.value.status_code == 409
    board.command(Command(action="stop"))
    await asyncio.gather(*list(board.tasks.values()))
    assert not board.tasks


async def test_flash_requests(monkeypatch):
    from app.config.settings import Settings
    from app.providers.deepseek import DeepSeekProvider
    from app.schemas.common import TokenUsage

    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)
    seen = []

    def handle(request):
        body = json.loads(request.content)
        seen.append(body)
        if body.get("stream"):
            return httpx.Response(200, text="data: [DONE]\n")
        if body.get("tools"):
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "tool_calls": [
                                    {
                                        "type": "function",
                                        "function": {"name": "probe", "arguments": "{}"},
                                    }
                                ]
                            },
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    async with httpx.AsyncClient(
        base_url="https://test", transport=httpx.MockTransport(handle)
    ) as client:
        p = DeepSeekProvider(Settings(_env_file=None, deepseek_api_key="fake"), client)
        await p.generate([])
        await p.choose_tool([], [{"function": {"name": "probe"}}], TokenUsage())
        assert [part async for part in p.stream([])] == []
    assert len(seen) == 3 and all(
        b["model"] == "deepseek-flash" and b["thinking"] == {"type": "disabled"} for b in seen
    )
