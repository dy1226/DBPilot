"""Exercise normal, waiting and recovery states without touching any application data."""

import asyncio

import httpx
import uvicorn

from app.config.settings import Settings
from app.main import create_app
from scripts.dbpilot_pool import create_pool_app


async def run(settings: Settings):
    if settings.domain != "dbpilot" or not settings.dbpilot_live:
        raise RuntimeError("Set DOMAIN=dbpilot and DBPILOT_LIVE=true")
    pool_app = create_pool_app(settings)
    server = uvicorn.Server(
        uvicorn.Config(
            pool_app,
            host="127.0.0.1",
            port=settings.dbpilot_pool_port,
            access_log=False,
            log_level="warning",
        )
    )
    background = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(12):
            while not server.started:
                if background.done():
                    await background
                    raise RuntimeError("Pool failed to start")
                await asyncio.sleep(0.05)
        app = create_app(settings)
        headers = {"Authorization": "Bearer " + settings.dbpilot_live_token.get_secret_value()}
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers
            ) as client,
        ):

            async def check(message="订单服务数据库连接超时", target="orders-lab"):
                response = await client.post(
                    "/api/v1/chat", json={"target_id": target, "message": message}
                )
                response.raise_for_status()
                result = response.json()
                report = result["diagnosis"]
                saved = await client.get("/api/v1/diagnoses/" + report["run_id"])
                saved.raise_for_status()
                assert saved.json()["diagnosis"]["finding"] == report["finding"]
                print(
                    report["finding"],
                    result["answer"],
                    [o["status"] for o in report["observations"]],
                    flush=True,
                )
                return report["finding"]

            normal = await check()
            pool = pool_app.state.lab

            async def borrower():
                async with pool.acquire():
                    pass

            async with pool.acquire(), pool.acquire():
                waiting = asyncio.create_task(borrower())
                await asyncio.sleep(0)
                busy = await check()
            await asyncio.wait_for(waiting, 3)
            recovered = await check()
            await check("MySQL 当前锁等待")
            await check("查看 Redis 缓存淘汰", "cache-lab")
            await check("查看 Redis 慢日志", "cache-lab")
            assert (normal, busy, recovered) == ("no_signal", "pool_wait", "no_signal")
    finally:
        server.should_exit = True
        await background


if __name__ == "__main__":
    asyncio.run(run(Settings()))
