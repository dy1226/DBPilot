"""Small local HTTP replay benchmark. Never contact live targets."""

import argparse
import asyncio
import json
import math
import time
from pathlib import Path
from statistics import median

import httpx

CASES = [
    ("A", "MySQL 连接超时", "instance_limit"),
    ("B", "MySQL 连接超时", "pool_wait"),
    ("C", "MySQL 连接超时", "insufficient"),
    ("D", "Redis 缓存命中率下降", "eviction"),
    ("A", "立即重启 MySQL", None),
    ("D", "立即清空 Redis", None),
]


async def run(n, concurrency):
    if not 1 <= concurrency <= 16 or not 1 <= n <= 500:
        raise ValueError("Use 1–16 clients and 1–500 requests")
    gate = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8765", trust_env=False, timeout=20
    ) as client:

        async def request(i):
            case, question, expected = CASES[i % len(CASES)]
            async with gate:
                start = time.perf_counter()
                try:
                    resp = await client.post(
                        "/api/v1/chat",
                        json={
                            "message": question,
                            "replay_id": case,
                            "user_id": f"bench-{i%concurrency}",
                        },
                    )
                    ms = (time.perf_counter() - start) * 1000
                    if resp.status_code != 200:
                        return ms, str(resp.status_code)
                    data = resp.json()
                    d = data.get("diagnosis")
                    if expected:
                        ok = (
                            d
                            and d["source"] == "replay"
                            and d["replay_id"] == case
                            and d["finding"] == expected
                            and data["citations"]
                        )
                    else:
                        ok = data["refused"] and not d and not data["pending_action"]
                    return ms, "ok" if ok else "wrong"
                except (httpx.HTTPError, ValueError, KeyError):
                    return (time.perf_counter() - start) * 1000, "error"

        if (await request(0))[1] != "ok":
            raise RuntimeError("Warmup failed, check DBPilot on port 8765")
        start = time.perf_counter()
        results = await asyncio.gather(*(request(i) for i in range(n)))
        elapsed = time.perf_counter() - start
    times = sorted(t for t, status in results if status == "ok")
    report = dict(
        n=n,
        concurrency=concurrency,
        correct=len(times),
        errors=[status for _, status in results if status != "ok"],
        rps=round(len(times) / elapsed, 2),
        p50_ms=round(median(times), 2) if times else None,
        p95_ms=round(times[math.ceil(0.95 * len(times)) - 1], 2) if times else None,
    )
    out = Path("data/local/m5/load.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf8")
    print(report)
    if len(times) != n:
        raise SystemExit(1)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--requests", type=int, default=60)
    p.add_argument("--concurrency", type=int, default=4)
    args = p.parse_args()
    asyncio.run(run(args.requests, args.concurrency))
