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
WORK = "mysql.workload_summary"
RECENT = "redis.window_summary"
APP = "app.business_summary"
SHOP = "shoplab"

GUIDES = {
    SHOP: (CONNECTIONS, POOL, LOCKS, WORK, MEMORY, RECENT, APP),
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
                if name == WORK:

                    async def counters():
                        await cur.execute("""SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.global_status
                            WHERE VARIABLE_NAME IN ('Uptime','Questions','Handler_commit','Handler_rollback',
                            'Slow_queries','Handler_read_rnd_next','Select_scan','Innodb_buffer_pool_reads',
                            'Innodb_buffer_pool_read_requests','Innodb_row_lock_waits')""")
                        return {k.lower(): int(v) for k, v in await cur.fetchall()}

                    async def digests():
                        await cur.execute("""SELECT DIGEST, COUNT_STAR,SUM_TIMER_WAIT,SUM_ROWS_EXAMINED,
                            SUM_ROWS_SENT,SUM_NO_INDEX_USED FROM performance_schema.events_statements_summary_by_digest
                            WHERE SCHEMA_NAME='shoplab' AND DIGEST IS NOT NULL ORDER BY SUM_TIMER_WAIT DESC LIMIT 128""")
                        return {k: tuple(map(int, v)) for k, *v in await cur.fetchall()}

                    before_work = await counters()
                    extra: dict[str, int] = {}
                    if self.s.dbpilot_shoplab_digest:
                        initial = await digests()
                    await asyncio.sleep(self.delay)
                    after_work = await counters()
                    if self.s.dbpilot_shoplab_digest:
                        final = await digests()
                        for digest, row in final.items():
                            if digest not in initial and len(initial) == 128:
                                continue
                            old = initial.get(digest, (0,) * 5)
                            n, ps, examined, sent, unindexed = (
                                delta(a, b) for a, b in zip(old, row, strict=True)
                            )
                            if n and ps // n // 1000000 > extra.get("avg_us", 0):
                                extra = dict(
                                    digest_id=int(digest[:12], 16),
                                    executions=n,
                                    avg_us=ps // n // 1000000,
                                    examined=examined,
                                    sent=sent,
                                    no_index=unindexed,
                                )
                        await cur.execute("""SELECT COUNT(*), COALESCE(MAX(TIMER_WAIT),0)
                            FROM performance_schema.events_transactions_current WHERE STATE='ACTIVE' AND TIMER_WAIT>=1000000000000""")
                        count, longest = await cur.fetchone()
                        extra.update(long_transactions=count, longest_ms=int(longest) // 1000000000)
                    fields = (
                        "questions",
                        "handler_commit",
                        "handler_rollback",
                        "slow_queries",
                        "handler_read_rnd_next",
                        "select_scan",
                        "innodb_buffer_pool_reads",
                        "innodb_buffer_pool_read_requests",
                        "innodb_row_lock_waits",
                    )
                    delta(before_work["uptime"], after_work["uptime"])
                    return observed(
                        name,
                        **extra,
                        **{key: delta(before_work[key], after_work[key]) for key in fields},
                    )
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

    async def business(self) -> Observation:
        bounds = (5, 10, 25, 50, 100, 250, 500, 1000, 3000, 0)
        fields = (
            "requests",
            "errors",
            "total_us",
            "checkout",
            "checkout_us",
            "rollbacks",
            "hits",
            "misses",
            "cache_errors",
            "not_found",
            "overlap",
        )
        async with httpx.AsyncClient(timeout=1, trust_env=False) as client:

            async def sample():
                r = await client.get(f"http://127.0.0.1:{self.s.dbpilot_pool_port}/signals")
                r.raise_for_status()
                data = r.json()
                events = data["events"]
                values = {k: events.get(k, 0) for k in fields}
                values.update({f"latency_{b}": events.get(f"latency_{b}", 0) for b in bounds})
                if not data["epoch"] or any(
                    type(v) is not int or v < 0 for v in (*values.values(), data["same_product"])
                ):
                    raise ValueError("Invalid counters")
                return data["epoch"], values, data["same_product"]

            epoch, a, x = await sample()
            await asyncio.sleep(self.delay)
            current, b, y = await sample()
            if current != epoch:
                raise Reset
            values = {k: delta(a[k], b[k]) for k in fields}
            cumulative = 0
            for bound in bounds:
                cumulative += delta(a[f"latency_{bound}"], b[f"latency_{bound}"])
                if values["requests"] and cumulative * 100 >= 95 * values["requests"]:
                    if bound:
                        values["p95_upper_ms"] = bound
                    else:
                        values["p95_over_3000"] = 1
                    break
            for count, total in (("requests", "total_us"), ("checkout", "checkout_us")):
                values[count + "_avg_ms"] = values.pop(total) // max(1, values[count]) // 1000
            return observed(APP, **values, same_product=max(x, y))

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
            if name == RECENT:
                info = await client.info()
                last = await client.slowlog_get(1)
                marker = last[0]["id"] if last else -1
                await asyncio.sleep(self.delay)
                recent = await client.slowlog_get(32)
                now = await client.info()
                if info["run_id"] != now["run_id"] or (
                    marker >= 0 and (not recent or recent[0]["id"] < marker)
                ):
                    raise Reset
                durations = [int(row["duration"]) for row in recent if row["id"] > marker]
                return observed(
                    name,
                    entries=len(durations),
                    max_us=max(durations, default=0),
                    clients=now["connected_clients"],
                    blocked=now["blocked_clients"],
                    commands=delta(
                        info["total_commands_processed"], now["total_commands_processed"]
                    ),
                )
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
                if name in (WORK, RECENT, APP) and not self.s.dbpilot_shoplab:
                    raise PermissionError
                if name == APP:
                    return await self.business()
                if name in (CONNECTIONS, LOCKS, WORK):
                    return await self.mysql(name)
                if name in (MEMORY, LATENCY, RECENT):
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
