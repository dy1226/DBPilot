"""Single-process controller for a disposable, private Windows lab."""

import asyncio
import os
import socket
import tempfile
import uuid
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager, nullcontext
from pathlib import Path

import httpx

from . import runtime, seed

PORT = 28081
SCENARIOS = {
    "pool": "pool_wait",
    "lock": "lock_wait",
    "eviction": "eviction",
    "expiration": "cache_avalanche",
    "redis-slow": "slow_commands",
    "offline": "redis_unavailable",
    "slow-sql": "slow_sql",
    "scan": "full_scan",
    "hot": "hot_inventory",
    "breakdown": "cache_breakdown",
    "penetration": "cache_penetration",
    "connections": "connection_pressure",
}


@asynccontextmanager
async def fault(name, shop, client, home):
    if (
        home != runtime.HOME
        or not home.name.startswith("fault-")
        or (runtime.MYSQL, runtime.REDIS) != (23306, 26379)
    ):
        raise RuntimeError("Only a disposable fault lab may run experiments")
    redis = shop.cache
    stop = asyncio.Event()
    async with AsyncExitStack() as stack:

        async def hold():
            return await stack.enter_async_context(shop.cursor(write=True))

        async def product(pid):
            return await client.get(f"/products/{pid}")

        async def cycle():
            await product(1)

        if name == "pool":
            for _ in range(shop.pool.maxsize):
                await hold()

            async def cycle():
                await client.get("/products")
        elif name in ("lock", "hot"):
            c = await hold()
            await c.execute("SELECT stock FROM inventory WHERE product_id=1 FOR UPDATE")
            await c.fetchone()

            async def cycle():
                await client.post(
                    "/orders",
                    timeout=130,
                    json={
                        "user_id": 1,
                        "request_id": uuid.uuid4().hex,
                        "items": [{"product_id": 1, "quantity": 1}],
                    },
                )
        elif name == "connections":
            import aiomysql

            creds = runtime.keys()
            # Keep four slots open for all concurrent MySQL probes and a control connection.
            for _ in range(runtime.MAX_CONNECTIONS - shop.pool.size - 4):
                conn = await aiomysql.connect(
                    host=runtime.HOST,
                    port=runtime.MYSQL,
                    user="shop_app",
                    password=creds["shop_app"],
                    connect_timeout=2,
                )
                stack.callback(conn.close)
        elif name == "eviction":
            old = (await redis.config_get("maxmemory"))["maxmemory"]
            await redis.config_set("maxmemory", 4194304)
            stack.push_async_callback(redis.config_set, "maxmemory", old)
            keys = [f"lab:pad:{i}" for i in range(96)]
            stack.push_async_callback(redis.delete, *keys)
            pos = 0

            async def cycle():
                nonlocal pos
                async with redis.pipeline(transaction=False) as pipe:
                    for _ in range(8):
                        pipe.set(keys[pos % len(keys)], "x" * 65536, ex=5)
                        pos += 1
                    await pipe.execute()
                await product(1)
        elif name == "expiration":
            ids = range(2, 18)
            keys = [f"shoplab:product:{i}" for i in ids]

            async def cycle():
                async with redis.pipeline(transaction=False) as pipe:
                    for key in keys:
                        pipe.pexpire(key, 60)
                    await pipe.execute()
                await asyncio.sleep(0.09)
                await asyncio.gather(*(product(i) for i in ids))
        elif name == "redis-slow":
            key = "lab:sort"
            old = (await redis.config_get("slowlog-log-slower-than"))["slowlog-log-slower-than"]
            await redis.config_set("slowlog-log-slower-than", 500)
            stack.push_async_callback(redis.config_set, "slowlog-log-slower-than", old)
            stack.push_async_callback(redis.delete, key)
            await redis.rpush(key, *[str(i * 719 % 12001) for i in range(12000)])

            async def cycle():
                await redis.sort(key, store="lab:sorted")
                await product(1)

            stack.push_async_callback(redis.delete, "lab:sorted")
        elif name == "offline":

            async def restore():
                await asyncio.to_thread(runtime.start)
                await redis.connection_pool.disconnect()

            stack.push_async_callback(restore)
            await asyncio.to_thread(runtime.cache().shutdown, nosave=True)
        elif name in ("scan", "slow-sql"):
            c = await hold()
            if name == "slow-sql":
                await c.execute("SET SESSION long_query_time=0.005")
                stack.push_async_callback(c.execute, "SET SESSION long_query_time=DEFAULT")

            async def cycle():
                if name == "slow-sql":
                    await c.execute(
                        """SELECT /*+ MAX_EXECUTION_TIME(800) */ SUM(CRC32(REPEAT(CONCAT(product_id,quantity,unit_price),20))) FROM order_items"""
                    )
                else:
                    await c.execute(
                        "SELECT /*+ MAX_EXECUTION_TIME(800) */ COUNT(*) FROM order_items WHERE quantity=2"
                    )
                await c.fetchone()
                await product(1)
        elif name == "breakdown":
            # A local SELECT may finish before concurrent readers arrive. Model a
            # remote origin's round trip only for the duration of this experiment.
            stack.callback(setattr, shop, "origin_delay", shop.origin_delay)
            shop.origin_delay = 0.045

            async def cycle():
                await redis.delete("shoplab:product:1")
                await asyncio.gather(*(product(1) for _ in range(10)))
        elif name == "penetration":

            async def cycle():
                await product(9999999)
        else:
            raise ValueError("Unknown experiment")

        async def drive():
            while not stop.is_set():
                await cycle()
                await asyncio.sleep(0.08)

        tasks = [asyncio.create_task(drive()) for _ in range(3 if name == "hot" else 1)]
        try:
            yield
        finally:
            stop.set()
            # Release blocking transactions before draining their waiters.
            if name in ("pool", "lock", "hot"):
                await stack.aclose()
            await asyncio.gather(*tasks)


async def diagnose(client, session=None):
    payload = {
        "message": "现在恢复了吗？" if session else "为什么现在下单这么慢？",
        "target_id": "orders-lab",
    }
    if session:
        payload["session_id"] = session
    result = await client.post("/api/v1/chat", json=payload)
    result.raise_for_status()
    data = result.json()
    print(data["answer"], flush=True)
    report = data["diagnosis"]
    if not report or len(report["observations"]) != 7:
        raise RuntimeError("Incomplete joint diagnosis")
    return report["finding"], data["session_id"]


async def stages(args, shop, client, agent, home):
    async def baseline():
        while True:
            await client.get("/products/1")
            await asyncio.sleep(0.12)

    traffic = asyncio.create_task(baseline())
    errors = []
    try:
        initial, _ = await diagnose(agent)
        if initial != "no_signal":
            raise RuntimeError("Unhealthy baseline")
        for name in SCENARIOS if args.scenario == "all" else [args.scenario]:
            print("START", name, flush=True)
            async with asyncio.timeout(args.duration + 8):
                async with fault(name, shop, client, home):
                    until = asyncio.get_running_loop().time() + args.duration
                    await asyncio.sleep(1)
                    finding, session = await diagnose(agent)
                    await asyncio.sleep(max(0, until - asyncio.get_running_loop().time()))
            await asyncio.sleep(0.5)
            recovered, _ = await diagnose(agent, session)
            print("RESULT", name, finding, recovered, flush=True)
            if finding != SCENARIOS[name] or recovered != "no_signal":
                errors.append(name)
            await asyncio.sleep(args.recovery)
    finally:
        traffic.cancel()
        await asyncio.gather(traffic, return_exceptions=True)
    if errors:
        raise RuntimeError("Unexpected results: " + ", ".join(errors))


@asynccontextmanager
async def serve(app, sock, lifespan):
    import uvicorn

    class LocalServer(uvicorn.Server):
        def capture_signals(self):
            # The outer asyncio.run owns Ctrl+C and the cleanup stack.
            return nullcontext()

    server = LocalServer(
        uvicorn.Config(app, access_log=False, log_level="warning", lifespan=lifespan)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Server failed to start")
                await asyncio.sleep(0.05)
        yield
    finally:
        server.should_exit = True
        await task


async def exercise(args, home, sock):
    from dotenv import dotenv_values

    from app.config.settings import Settings
    from app.main import create_app

    from .main import create_app as shop_app

    env = home / "live.env"
    with env.open("a") as f:
        f.write(
            f"DBPILOT_SHOPLAB=true\nDBPILOT_SHOPLAB_DIGEST=true\nDBPILOT_AGENT=true\nDBPILOT_POOL_PORT={PORT}\n"
        )
    print("Live profile:", env, flush=True)
    cfg = Settings(
        _env_file=None,
        dbpilot_backend="offline",
        dbpilot_qdrant_url="",
        dbpilot_llm=False,
        dbpilot_memory=True,
        dbpilot_index_dir=str(home / "index"),
        database_url="sqlite+aiosqlite:///:memory:",
        log_level="WARNING",
        **{k.lower(): v for k, v in dotenv_values(env).items()},
    )
    app = shop_app(4, cache_timeout=0.25)
    pilot = create_app(cfg)
    async with (
        serve(app, sock, "on"),
        pilot.router.lifespan_context(pilot),
        AsyncExitStack() as stack,
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{PORT}", trust_env=False, timeout=8
        ) as client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=pilot),
            base_url="http://test",
            headers={"Authorization": "Bearer " + cfg.dbpilot_live_token.get_secret_value()},
        ) as agent,
    ):
        if args.command == "evaluate":
            from .evaluation import Evaluation

            evaluator = Evaluation(args.scenario, args.rounds, args.duration)
            await evaluator.execute(app.state.shop, client, agent, home)
            if evaluator.run["summary"]["passed"] != evaluator.run["total"]:
                raise SystemExit(1)
            return
        if args.command == "console":
            from .dashboard import launch

            await launch(app.state.shop, client, agent, home)
            return
        if args.workbench:
            ui = stack.enter_context(socket.socket())
            ui.bind((runtime.HOST, 28000))
            await stack.enter_async_context(serve(pilot, ui, "off"))
            print("Workbench http://127.0.0.1:28000/", flush=True)
        await stages(args, app.state.shop, client, agent, home)


def run(args):
    if os.name != "nt":
        raise RuntimeError("The disposable lab requires Windows")
    with ExitStack() as changes:
        for name in ("HOME", "KEYS", "MYSQL", "REDIS", "MAX_CONNECTIONS", "EXTENDED_OBSERVER"):
            changes.callback(setattr, runtime, name, getattr(runtime, name))
        changes.callback(setattr, seed, "PLAN", seed.PLAN)
        if not os.getenv("DBPILOT_REDIS_EXE"):
            changes.callback(os.environ.pop, "DBPILOT_REDIS_EXE", None)
        run_isolated(args)


def run_isolated(args):
    if not os.getenv("DBPILOT_REDIS_EXE") and runtime.KEYS.exists():
        os.environ["DBPILOT_REDIS_EXE"] = runtime.keys()["redis_exe"]
    parent = runtime.HOME.parent
    parent.mkdir(parents=True, exist_ok=True)
    with (
        socket.socket() as sock,
        tempfile.TemporaryDirectory(dir=parent, prefix="fault-") as folder,
    ):
        sock.bind((runtime.HOST, PORT))
        home = Path(folder)
        runtime.HOME = home
        runtime.KEYS = home / "credentials.json"
        runtime.MYSQL, runtime.REDIS = 23306, 26379
        runtime.MAX_CONNECTIONS = 32
        runtime.EXTENDED_OBSERVER = True
        seed.PLAN = home / "seed.json"
        try:
            runtime.init()
            seed.seed("mini", 42)
            seed.warmup()
            asyncio.run(exercise(args, home, sock))
        finally:
            if runtime.KEYS.exists():
                runtime.stop()
