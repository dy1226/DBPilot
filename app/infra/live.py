"""Local-only, bounded observation probes. Never return SQL, keys or raw errors."""

import asyncio
from datetime import datetime

import httpx

from app.config.settings import Settings
from app.core.time import utcnow
from app.schemas.diagnosis import Observation

CONNECTIONS = "mysql.connection_summary"
LOCKS = "mysql.lock_summary"
POOL = "app.pool_summary"
MEMORY = "redis.memory_summary"
LATENCY = "redis.latency_summary"

GUIDES = {
    "mysql_connections": (CONNECTIONS, POOL),
    "mysql_locks": (LOCKS,),
    "redis_memory": (MEMORY,),
    "redis_latency": (LATENCY,),
}

STATUS_SQL = """SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.global_status
WHERE VARIABLE_NAME IN ('Threads_connected','Connection_errors_max_connections','Uptime')"""
LOCK_SQL = """SELECT COUNT(*),COUNT(DISTINCT BLOCKING_ENGINE_TRANSACTION_ID)
FROM performance_schema.data_lock_waits"""


class Reset(Exception):
    """Two observations belong to incompatible windows."""


def delta(before: int, after: int) -> int:
    if after < before:
        raise Reset
    return after - before


def observed(name: str, **values: int) -> Observation:
    return Observation(tool=name, status="ok", values=values, sampled_at=utcnow())


class LiveProbes:
    def __init__(self, settings: Settings):
        self.s = settings
        self.delay = settings.dbpilot_sample_ms / 1000

    async def mysql(self, name: str) -> Observation:
        if not self.s.dbpilot_mysql_password.get_secret_value():
            raise PermissionError
        import aiomysql

        conn = await aiomysql.connect(
            host="127.0.0.1",
            port=self.s.dbpilot_mysql_port,
            user="dbpilot",
            password=self.s.dbpilot_mysql_password.get_secret_value(),
            autocommit=True,
            connect_timeout=2,
        )
        try:
            async with conn.cursor() as cur:
                if name == LOCKS:
                    await cur.execute(LOCK_SQL)
                    waits, blockers = await cur.fetchone()
                    return observed(name, wait_edges=waits, blockers=blockers)
                await cur.execute("SELECT @@GLOBAL.max_connections")
                limit = (await cur.fetchone())[0]

                async def snapshot():
                    await cur.execute(STATUS_SQL)
                    return {key.lower(): int(value) for key, value in await cur.fetchall()}

                before = await snapshot()
                await asyncio.sleep(self.delay)
                after = await snapshot()
                delta(before["uptime"], after["uptime"])
                counter = "connection_errors_max_connections"
                return observed(
                    name,
                    connected=after["threads_connected"],
                    limit=limit,
                    rejected_delta=delta(before[counter], after[counter]),
                )
        finally:
            conn.close()

    async def pool(self) -> Observation:
        # Sample in the same interval as the instance connection counters.
        await asyncio.sleep(self.delay)
        async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
            r = await client.get(f"http://127.0.0.1:{self.s.dbpilot_pool_port}/pool")
            r.raise_for_status()
            obj = r.json()
        fields = {k: obj[k] for k in ("active", "limit", "waiters")}
        if (
            any(type(x) is not int or x < 0 for x in fields.values())
            or not fields["limit"]
            or fields["active"] > fields["limit"]
        ):
            raise ValueError("invalid pool sample")
        return observed(POOL, **fields)

    async def redis(self, name: str) -> Observation:
        from redis.asyncio import Redis

        if not self.s.dbpilot_redis_password.get_secret_value():
            raise PermissionError
        client = Redis(
            host="127.0.0.1",
            port=self.s.dbpilot_redis_port,
            username=self.s.dbpilot_redis_user or None,
            password=self.s.dbpilot_redis_password.get_secret_value(),
            socket_timeout=1,
            socket_connect_timeout=1,
        )
        try:
            if name == LATENCY:
                rows = await client.slowlog_get(16)
                durations = [int(row["duration"]) for row in rows]
                result = observed(name, entries=len(rows), max_us=max(durations, default=0))
                if not rows:
                    result.status = "empty"
                return result
            before = await client.info()
            await asyncio.sleep(self.delay)
            after = await client.info()
            if before["run_id"] != after["run_id"]:
                raise Reset
            delta(before["uptime_in_seconds"], after["uptime_in_seconds"])
            result = observed(
                name,
                used_bytes=after["used_memory"],
                limit_bytes=after["maxmemory"],
                evicted_delta=delta(before["evicted_keys"], after["evicted_keys"]),
                expired_delta=delta(before["expired_keys"], after["expired_keys"]),
                hits_delta=delta(before["keyspace_hits"], after["keyspace_hits"]),
                misses_delta=delta(before["keyspace_misses"], after["keyspace_misses"]),
            )
            policy = after.get("maxmemory_policy")
            if policy in {
                "noeviction",
                "allkeys-lru",
                "allkeys-lfu",
                "allkeys-random",
                "volatile-lru",
                "volatile-lfu",
                "volatile-ttl",
                "volatile-random",
            }:
                result.policy = policy
            return result
        finally:
            await client.aclose()

    async def read(self, name: str) -> Observation:
        try:
            async with asyncio.timeout(self.delay + 2):
                if name == POOL:
                    return await self.pool()
                if name in (CONNECTIONS, LOCKS):
                    return await self.mysql(name)
                if name in (MEMORY, LATENCY):
                    return await self.redis(name)
                raise PermissionError
        except Reset:
            return Observation(tool=name, status="stale", values={}, sampled_at=utcnow())
        except Exception as exc:
            code = exc.args[0] if exc.args else None
            denied = (
                isinstance(exc, PermissionError)
                or type(exc).__name__ in ("AuthenticationError", "NoPermissionError")
                or code in (1044, 1045, 1142, 1227)
            )
            return Observation(
                tool=name,
                status="denied" if denied else "unavailable",
                values={},
                sampled_at=utcnow(),
            )

    async def collect(self, guide: str) -> tuple[datetime, list[Observation]]:
        start = utcnow()
        rows = await asyncio.gather(*(self.read(name) for name in GUIDES[guide]))
        return start, list(rows)
