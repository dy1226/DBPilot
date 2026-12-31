"""Bounded local traffic only. One independent shopping session per virtual user."""

import asyncio
import json
import random
import uuid
from time import perf_counter

import httpx

from .stats import Stats

URL = "http://127.0.0.1:18081"
PROFILES = {
    "daily": (5, 60),
    "normal": (20, 120),
    "peak": (50, 120),
    "flash": (100, 30),
    "step": (100, 120),
    "burst": (100, 90),
}


def active(profile, maximum, progress):
    if profile == "step":
        return min(maximum, (5, 20, 50, maximum)[min(3, int(progress * 4))])
    if profile == "burst" and not 0.33 <= progress < 0.67:
        return min(5, maximum)
    return maximum


class Shopper:
    def __init__(self, uid, products, flash, rng):
        self.uid = uid
        self.products = products
        self.flash = flash
        self.rng = rng
        self.pid = self.pick()
        self.pending = None

    def pick(self):
        if self.flash:
            return 1
        hot = max(1, self.products // 5)
        if self.rng.random() < 0.8 or hot == self.products:
            return self.rng.randint(1, hot)
        return self.rng.randint(hot + 1, self.products)

    def action(self):
        uid = self.uid
        x = self.rng.random()
        if self.pending and (self.flash or x < 0.1):
            return "POST /orders/{order_id}/pay", dict(user_id=uid, request_id=uuid.uuid4().hex)
        if self.flash or x >= 0.9:
            return "POST /orders", dict(
                user_id=uid,
                request_id=uuid.uuid4().hex,
                items=[dict(product_id=self.pid, quantity=1)],
            )
        if x < 0.45:
            self.pid = self.pick()
            return "GET /products/{product_id}", {}
        if x < 0.6:
            return "GET /products", dict(after=self.rng.randrange(self.products))
        if x < 0.7:
            return "GET /products/search", dict(q=self.rng.choice(["耳机", "键盘", "鼠标", "手表"]))
        if x < 0.77:
            return "POST /cart/items", dict(user_id=uid, product_id=self.pid, quantity=1)
        if x < 0.8:
            return "GET /cart", dict(user_id=uid)
        return "GET /orders", dict(user_id=uid)

    async def request(self, client, stats):
        route, body = self.action()
        method, path = route.split()
        url = path.format(product_id=self.pid, order_id=self.pending)
        start = perf_counter()
        try:
            response = await client.request(
                method, url, **({"params": body} if method == "GET" else {"json": body})
            )
            status = response.status_code
            if response.is_success and route == "POST /orders":
                self.pending = response.json()["id"]
            elif path.endswith("/pay"):
                self.pending = None
        except httpx.TimeoutException:
            status = "timeout"
        except httpx.RequestError:
            status = "network"
        stats.record(route, status, (perf_counter() - start) * 1000)


async def simulate(client, scenario, concurrency, duration, rps, seed):
    if scenario not in PROFILES or not (
        1 <= concurrency <= 100 and 1 <= duration <= 600 and 1 <= rps <= 300
    ):
        raise ValueError("Use 1-100 clients, 1-600 seconds, 1-300 requests per second")

    async def snapshot():
        response = await client.get("/metrics")
        response.raise_for_status()
        info = response.json()
        if info.get("service") != "shoplab" or not info.get("users") or not info.get("products"):
            raise RuntimeError("Expected a seeded ShopLab service")
        return info

    initial = await snapshot()
    stats = Stats()
    end = stats.start + duration
    slot = stats.start
    monitor = {"peak_waiters": 0, "peak_active": 0, "samples": 0}

    async def worker(index):
        nonlocal slot
        rng = random.Random(seed + index)
        shopper = Shopper(
            rng.randint(1, initial["users"]), initial["products"], scenario == "flash", rng
        )
        while perf_counter() < end:
            if index >= active(scenario, concurrency, (perf_counter() - stats.start) / duration):
                await asyncio.sleep(0.1)
                continue
            now = perf_counter()
            scheduled = max(now, slot)
            slot = scheduled + 1 / rps
            if scheduled >= end:
                break
            await asyncio.sleep(scheduled - now)
            if perf_counter() >= end:
                break
            if index >= active(scenario, concurrency, (perf_counter() - stats.start) / duration):
                continue
            await shopper.request(client, stats)
            await asyncio.sleep(rng.uniform(0.03, 0.18))

    async def watch():
        for second in range(1, duration + 1):
            if perf_counter() >= end:
                break
            await asyncio.sleep(max(0, stats.start + second - perf_counter()))
            try:
                info = await snapshot()
            except httpx.HTTPError:
                continue
            monitor["samples"] += 1
            for key in ("waiters", "active"):
                monitor["peak_" + key] = max(monitor["peak_" + key], info["pool"][key])
            print(
                json.dumps(
                    dict(
                        **stats.summary(),
                        pool=info["pool"],
                        hit_pct=info["hit_pct"],
                    )
                ),
                flush=True,
            )

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(watch())
        for index in range(concurrency):
            tasks.create_task(worker(index))
    report = dict(
        scenario=scenario, concurrency=concurrency, rps_limit=rps, **stats.summary(), **monitor
    )
    try:
        last = await snapshot()
        delta = {k: v - initial["events"].get(k, 0) for k, v in last["events"].items()}
        report["app_events"] = delta
        hits = delta.get("hits", 0)
        lookups = hits + delta.get("misses", 0)
        report["cache_hit_pct"] = round(100 * hits / lookups, 2) if lookups else None
    except httpx.HTTPError:
        report["app_events"] = None
    return report


async def run(args):
    users, seconds = PROFILES[args.scenario]
    async with httpx.AsyncClient(base_url=URL, timeout=5, trust_env=False) as client:
        report = await simulate(
            client,
            args.scenario,
            users if args.concurrency is None else args.concurrency,
            seconds if args.duration is None else args.duration,
            args.rps,
            args.seed,
        )
    print(json.dumps(report, indent=2))
    if report["requests"] != report["successes"] or not report["requests"]:
        raise SystemExit(1)
