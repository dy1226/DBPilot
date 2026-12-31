"""Loopback-only ShopLab API for synthetic users."""

import asyncio
import json
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from time import perf_counter

import aiomysql
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pymysql.err import IntegrityError, MySQLError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import runtime
from .orders import CartItem, Id, require_user, router
from .stats import Stats

HOT = "shoplab:hot"


class Shop:
    def __init__(self, pool, cache):
        self.pool = pool
        self.cache = cache
        self.waiters = 0
        self.events = Counter()
        self.stats = Stats()
        self.epoch = uuid.uuid4().hex
        self.updates = Counter()
        self.lookups = Counter()
        self.origin_delay = 0.0

    @asynccontextmanager
    async def track(self, counter, pid):
        counter[pid] += 1
        try:
            yield
        finally:
            counter[pid] -= 1
            if not counter[pid]:
                del counter[pid]

    def summary(self):
        return dict(
            active=self.pool.size - self.pool.freesize,
            limit=self.pool.maxsize,
            waiters=self.waiters,
        )

    @asynccontextmanager
    async def cursor(self, write=False):
        self.waiters += 1
        try:
            conn = await asyncio.wait_for(self.pool.acquire(), 3)
        finally:
            self.waiters -= 1
        try:
            if write:
                await conn.begin()
            async with conn.cursor(aiomysql.DictCursor) as c:
                yield c
            if write:
                await conn.commit()
        except BaseException:
            if write and not conn.closed:
                self.events["rollbacks"] += 1
                await conn.rollback()
            raise
        finally:
            self.pool.release(conn)

    async def product(self, pid):
        key = f"shoplab:product:{pid}"
        try:
            raw = await self.cache.get(key)
        except RedisError:
            self.events["cache_errors"] += 1
            raw = None
        if raw:
            self.events["hits"] += 1
            item = json.loads(raw)
        else:
            self.events["misses"] += 1
            if self.lookups[pid]:
                self.events["overlap"] += 1
            async with self.track(self.lookups, pid), self.cursor() as c:
                if self.origin_delay:
                    await asyncio.sleep(self.origin_delay)
                await c.execute(
                    """SELECT id,name,price,category_id FROM products
                    WHERE id=%s AND status='active'""",
                    (pid,),
                )
                item = await c.fetchone()
            if not item:
                self.events["not_found"] += 1
                raise HTTPException(404, "Unknown product")
            item["price"] = str(item["price"])
        try:
            async with self.cache.pipeline(transaction=False) as pipe:
                if not raw:
                    pipe.set(key, json.dumps(item), ex=3600 + pid % 600)
                pipe.zincrby(HOT, 1, str(pid))
                await pipe.execute()
        except RedisError:
            self.events["cache_errors"] += 1
        return item


def create_app(pool_size=10, cache_timeout=2):
    @asynccontextmanager
    async def lifespan(app):
        cfg = runtime.keys()
        pool = await aiomysql.create_pool(
            host=runtime.HOST,
            port=runtime.MYSQL,
            user="shop_app",
            password=cfg["shop_app"],
            db="shoplab",
            charset="utf8mb4",
            minsize=1,
            maxsize=pool_size,
            autocommit=True,
            connect_timeout=3,
            init_command="SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED",
        )
        cache = Redis(
            host=runtime.HOST,
            port=runtime.REDIS,
            password=cfg["redis"],
            decode_responses=True,
            socket_timeout=cache_timeout,
            socket_connect_timeout=cache_timeout,
        )
        try:
            shop = app.state.shop = Shop(pool, cache)
            async with shop.cursor() as c:
                await c.execute(
                    "SELECT (SELECT MAX(id) FROM users) users,MAX(id) products FROM products"
                )
                shop.sizes = await c.fetchone()
            await cache.ping()
            yield
        finally:
            await cache.aclose()
            pool.close()
            await pool.wait_closed()

    app = FastAPI(title="ShopLab", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    app.include_router(router)

    @app.middleware("http")
    async def observe(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "Local requests only"}, 403)
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse({"detail": "JSON required"}, 415)
        start = perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        if route and route.path.startswith(("/products", "/orders", "/cart")):
            events = request.app.state.shop.events
            events["requests"] += 1
            events["errors"] += int(response.status_code >= 400)
            duration = int((perf_counter() - start) * 1_000_000)
            events["total_us"] += duration
            bound = next(
                (ms for ms in (5, 10, 25, 50, 100, 250, 500, 1000, 3000) if duration <= ms * 1000),
                0,
            )
            events[f"latency_{bound}"] += 1
            if route.path == "/orders" and request.method == "POST":
                events["checkout"] += 1
                events["checkout_us"] += duration
            request.app.state.shop.stats.record(
                f"{request.method} {route.path}",
                response.status_code,
                (perf_counter() - start) * 1000,
            )
        return response

    @app.exception_handler(MySQLError)
    @app.exception_handler(TimeoutError)
    @app.exception_handler(RedisError)
    async def unavailable(request, exc):
        if isinstance(exc, IntegrityError):
            return JSONResponse({"detail": "Conflicting record"}, 409)
        return JSONResponse({"detail": "Storage unavailable or busy"}, 503)

    @app.get("/signals")
    async def signals():
        shop = app.state.shop
        return dict(
            epoch=shop.epoch,
            events=dict(shop.events),
            same_product=max(shop.updates.values(), default=0),
        )

    @app.get("/pool")
    async def pool():
        return app.state.shop.summary()

    @app.get("/metrics")
    async def metrics():
        shop = app.state.shop
        e = shop.events
        return dict(
            service="shoplab",
            **shop.sizes,
            pool=shop.summary(),
            events=dict(e),
            hit_pct=round(100 * e["hits"] / max(1, e["hits"] + e["misses"]), 2),
            **shop.stats.summary(),
        )

    @app.get("/products")
    async def products(
        category_id: Id | None = None,
        after: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=100),
    ):
        async with app.state.shop.cursor() as c:
            await c.execute(
                """SELECT id,name,price,category_id FROM products
            WHERE status='active' AND id>%s AND (%s IS NULL OR category_id=%s) ORDER BY id LIMIT %s""",
                (after, category_id, category_id, limit),
            )
            return await c.fetchall() or []

    @app.get("/products/search")
    async def search(q: str = Query(min_length=1, max_length=50)):
        async with app.state.shop.cursor() as c:
            await c.execute(
                """SELECT id,name,price,category_id FROM products
            WHERE status='active' AND LOCATE(%s,name)>0 ORDER BY id LIMIT 20""",
                (q,),
            )
            return await c.fetchall() or []

    @app.get("/products/hot")
    async def hot():
        rows = await app.state.shop.cache.zrevrange(HOT, 0, 19, withscores=True)
        return [dict(product_id=int(p), views=int(v)) for p, v in rows]

    @app.get("/products/{product_id}")
    async def product(product_id: Id):
        return await app.state.shop.product(product_id)

    @app.post("/cart/items")
    async def add(body: CartItem):
        shop = app.state.shop
        async with shop.cursor() as c:
            await require_user(c, body.user_id)
        await shop.product(body.product_id)
        key = f"shoplab:cart:{body.user_id}"
        async with shop.cache.pipeline() as pipe:
            pipe.hincrby(key, str(body.product_id), body.quantity)
            pipe.expire(key, 86400)
            qty, _ = await pipe.execute()
        return dict(product_id=body.product_id, quantity=qty)

    @app.get("/cart")
    async def cart(user_id: Id):
        rows = await app.state.shop.cache.hgetall(f"shoplab:cart:{user_id}")
        return [dict(product_id=int(p), quantity=int(q)) for p, q in rows.items()]

    return app


app = create_app()
