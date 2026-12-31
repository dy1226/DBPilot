import asyncio
import os
import random
import socket
from collections import Counter

import httpx
import pytest

from shoplab.stats import Stats
from shoplab.workload import Shopper, active, simulate


def test_stages_and_stats():
    assert [active("step", 100, t) for t in (0, 0.25, 0.5, 0.75)] == [5, 20, 50, 100]
    assert [active("burst", 100, t) for t in (0, 0.5, 0.9)] == [5, 100, 5]
    stats = Stats()
    stats.record("POST /orders", 200, 20)
    stats.record("GET /cart", "timeout", 100)
    data = stats.summary()
    assert data["timeout_pct"] == data["success_pct"] == 50
    assert data["p95_ms"] == 100


async def test_limits():
    for args in [(101, 1, 1), (1, 0, 1), (1, 1, 301)]:
        with pytest.raises(ValueError):
            await simulate(None, "normal", *args, 42)


async def test_http_failures():
    failures = iter([httpx.ReadTimeout("slow"), httpx.ConnectError("offline")])

    def fail(request):
        raise next(failures)

    stats = Stats()
    shopper = Shopper(1, 100, True, random.Random(42))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(fail), base_url="http://localhost"
    ) as client:
        for _ in range(2):
            await shopper.request(client, stats)
    assert stats.summary()["errors"] == {"POST /orders timeout": 1, "POST /orders network": 1}


@pytest.mark.skipif(os.getenv("SHOPLAB_TEST_WINDOWS") != "1", reason="temporary MySQL and Redis")
def test_shop(tmp_path, monkeypatch):
    from shoplab import runtime, seed, verify

    home = tmp_path / "business"
    with socket.socket() as a, socket.socket() as b:
        for s, attr in [(a, "MYSQL"), (b, "REDIS")]:
            s.bind((runtime.HOST, 0))
            monkeypatch.setattr(runtime, attr, s.getsockname()[1])
    for module in (runtime, verify):
        monkeypatch.setattr(module, "HOME", home)
    for module in (seed, verify):
        monkeypatch.setattr(module, "PLAN", home / "seed.json")
    monkeypatch.setattr(runtime, "KEYS", home / "credentials.json")
    runtime.init()
    try:
        seed.seed("mini", 42)
        with runtime.connect() as db, db.cursor() as c:
            c.execute(
                "UPDATE inventory SET initial_stock=initial_stock-stock+1,stock=1 WHERE product_id=499"
            )
        asyncio.run(exercise())
        verify.verify()
        seed.reset_data()
        assert not list(runtime.cache().scan_iter("shoplab:*"))
    finally:
        runtime.stop()


async def exercise():
    import uvicorn

    from app.config.settings import Settings
    from app.infra.live import POOL, LiveProbes
    from shoplab.main import create_app

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(3), log_level="warning", loop="asyncio"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                    await asyncio.sleep(0.05)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False
            ) as client:
                await check_orders(client)
                probe = LiveProbes(Settings(_env_file=None, dbpilot_pool_port=port))
                report, sample = await asyncio.gather(
                    simulate(client, "flash", 20, 3, 60, 42), probe.read(POOL)
                )
                print(report, sample)
                assert sample.status == "ok" and sample.values["limit"] == 3
                assert report["requests"] > 10 and not report["errors"]
                assert 1 <= report["samples"] <= 3
                assert report["app_events"]["payments"] > 0
                mixed = await simulate(client, "normal", 10, 3, 60, 42)
                print(mixed)
                assert not mixed["errors"] and len(mixed["routes"]) >= 5
                assert (await client.get("/pool")).json()["active"] == 0
        finally:
            server.should_exit = True
            await task


async def check_orders(client):
    from shoplab import runtime

    def stock(pid):
        with runtime.connect() as db, db.cursor() as c:
            c.execute("SELECT stock FROM inventory WHERE product_id=%s", (pid,))
            return c.fetchone()[0]

    def create(key, items):
        return client.post(
            "/orders",
            json={
                "user_id": 1,
                "request_id": key,
                "items": [{"product_id": i, "quantity": q} for i, q in items],
            },
        )

    for path in (
        "/products",
        "/products/search?q=M1",
        "/products/1",
        "/products/1",
        "/products/hot",
    ):
        assert (await client.get(path)).json()
    assert (await client.get("/metrics")).json()["events"]["hits"] == 1
    assert (await client.get("/products/999999")).status_code == 404
    await client.post("/cart/items", json={"user_id": 1, "product_id": 1, "quantity": 2})
    assert (await client.get("/cart?user_id=1")).json() == [{"product_id": 1, "quantity": 2}]
    before = stock(2)
    assert (await create("bad", [(2, 1), (499, 2)])).status_code == 409
    assert stock(2) == before
    attempts = await asyncio.gather(*(create(f"last{i}", [(499, 1)]) for i in range(8)))
    assert Counter(r.status_code for r in attempts) == {200: 1, 409: 7}
    assert stock(499) == 0
    oid = next(r.json()["id"] for r in attempts if r.is_success)
    for _ in range(2):
        assert (await client.post(f"/orders/{oid}/cancel", json={"user_id": 1})).is_success
    assert stock(499) == 1
    rows = await asyncio.gather(*(create("retry", [(3, 1), (2, 2)]) for _ in range(8)))
    assert all(r.is_success for r in rows), [r.text for r in rows]
    assert len({r.json()["id"] for r in rows}) == 1 and stock(2) == before - 2
    assert (await create("retry", [(2, 3)])).status_code == 409
    url = "/orders/" + str(rows[0].json()["id"])
    assert (await client.get(url + "?user_id=2")).status_code == 404
    assert (await client.get(url + "?user_id=1")).json()["status"] == "pending"
    paid = await asyncio.gather(
        *(client.post(url + "/pay", json={"user_id": 1, "request_id": "payment"}) for _ in range(5))
    )
    assert all(r.is_success for r in paid)
    assert (await client.post(url + "/cancel", json={"user_id": 1})).status_code == 409
    url = "/orders/" + str((await create("race", [(4, 1)])).json()["id"])
    both = await asyncio.gather(
        client.post(url + "/pay", json={"user_id": 1, "request_id": "race"}),
        client.post(url + "/cancel", json={"user_id": 1}),
    )
    assert sorted(r.status_code for r in both) == [200, 409]
