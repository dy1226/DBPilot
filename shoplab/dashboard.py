"""Local-only UI wrapper. Never installed in the regular DBPilot API."""

import asyncio
import json
import math
import re
import secrets
import socket
import time
from collections import deque
from contextlib import suppress
from pathlib import Path
from typing import Literal

import aiomysql
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError

from . import runtime
from .evaluation import ARCHIVE, Evaluation, ask, csv_report, traffic
from .experiments import SCENARIOS, fault, serve
from .workload import PROFILES, simulate

WEB = Path(__file__).with_name("web")
HOST = "127.0.0.1:28000"


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal[
        "traffic", "stop-traffic", "fault", "recover", "diagnose", "evaluate", "stop", "shutdown"
    ]
    scenario: str = Field(default="hot", max_length=24)
    profile: str = Field(default="normal", max_length=16)
    duration: int = Field(default=30, ge=1, le=600)
    users: int = Field(default=10, ge=1, le=100)
    rps: int = Field(default=50, ge=1, le=300)
    rounds: int = Field(default=1, ge=1, le=5)


def remaining(deadline):
    return max(0, math.ceil(deadline - time.monotonic())) if deadline else 0


def archive():
    paths = sorted(ARCHIVE.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [p.stem for p in paths if re.fullmatch("[a-f0-9]{32}", p.stem)][:30]


class Dashboard:
    def __init__(self, shop, client, agent, home):
        self.shop, self.client, self.agent, self.home = shop, client, agent, home
        self.samples = deque(maxlen=90)
        self.tasks = {}
        self.errors = deque(maxlen=5)
        self.exit = asyncio.Event()
        self.release = asyncio.Event()
        self.profile = self.scenario = self.evaluator = self.load_result = None
        self.phase = "idle"
        self.load_end = self.fault_end = 0
        self.reports = {}
        self.session = None
        self.read_lock = asyncio.Lock()
        self.secret = secrets.token_urlsafe(32)

    async def monitor(self):
        # Independent observer connection. No writes or involvement in the application pool.
        db = None
        password = runtime.keys()["dbpilot"]
        prev = self.shop.events.copy()
        t = time.monotonic()

        async def mysql():
            nonlocal db
            try:
                async with asyncio.timeout(0.8):
                    if db is None:
                        db = await aiomysql.connect(
                            host=runtime.HOST,
                            port=runtime.MYSQL,
                            user="dbpilot",
                            password=password,
                            autocommit=True,
                        )
                    async with db.cursor() as cur:
                        await cur.execute("""SELECT VARIABLE_VALUE,@@GLOBAL.max_connections,
                          (SELECT COUNT(*) FROM performance_schema.data_lock_waits)
                          FROM performance_schema.global_status WHERE VARIABLE_NAME='Threads_connected'""")
                        return tuple(map(int, await cur.fetchone()))
            except (OSError, TimeoutError, aiomysql.Error):
                if db:
                    db.close()
                db = None
                return None, None, None

        async def redis():
            try:
                async with asyncio.timeout(0.7):
                    return (await self.shop.cache.info("memory"))["used_memory"]
            except (RedisError, TimeoutError, OSError):
                return None

        try:
            while True:
                start = time.monotonic()
                (connected, limit, locks), used = await asyncio.gather(mysql(), redis())
                current = self.shop.events.copy()
                elapsed = max(0.01, time.monotonic() - t)
                t = time.monotonic()
                change = current - prev
                prev = current
                total = change["requests"]
                reads = change["hits"] + change["misses"]
                times = sorted(list(self.shop.stats.samples)[-total:]) if total else []
                self.samples.append(
                    dict(
                        at=int(time.time()),
                        phase=self.phase_name(),
                        connected=connected,
                        capacity=limit,
                        locks=locks,
                        redis_mb=round(used / 1048576, 2) if used is not None else None,
                        hit=round(100 * change["hits"] / reads, 1) if reads else None,
                        qps=round(total / elapsed, 1),
                        p95=round(times[math.ceil(len(times) * 0.95) - 1], 1) if times else None,
                        success=round(100 * (1 - change["errors"] / total), 1) if total else None,
                        orders=change["orders"],
                        **self.shop.summary(),
                    )
                )
                await asyncio.sleep(max(0.05, 1 - (time.monotonic() - start)))
        finally:
            if db:
                db.close()

    def phase_name(self):
        return self.evaluator.phase if "evaluate" in self.tasks else self.phase

    def state(self):
        ev = self.evaluator
        testing = "evaluate" in self.tasks
        return dict(
            samples=list(self.samples),
            jobs=list(self.tasks),
            phase=self.phase_name(),
            scenario=ev.current if testing else self.scenario,
            profile=self.profile,
            traffic_left=remaining(self.load_end),
            fault_left=remaining(ev.deadline if testing else self.fault_end),
            reports=self.reports,
            load=self.load_result,
            errors=list(self.errors),
            archive=archive(),
            evaluation=({k: v for k, v in ev.run.items() if k != "rows"} if ev else None),
        )

    def launch(self, key, func):
        async def guarded():
            try:
                await func()
            except Exception as exc:
                self.errors.append(f"{key} · {type(exc).__name__}")
            finally:
                self.tasks.pop(key, None)

        task = self.tasks[key] = asyncio.create_task(guarded())

        def discard(done):
            if self.tasks.get(key) is done:
                self.tasks.pop(key, None)

        task.add_done_callback(discard)

    async def diagnose(self, stage):
        async with self.read_lock:
            report, sid = await ask(self.agent, self.session if stage == "recovery" else None)
            if stage == "fault":
                self.session = sid
            self.reports[stage] = report

    async def experiment(self, cmd):
        self.session = None
        self.reports = {}
        self.phase = "baseline"
        try:
            async with traffic(self.client):
                await self.diagnose("baseline")
                if self.release.is_set():
                    return
                self.phase = "injecting"
                async with asyncio.timeout(cmd.duration + 12):
                    async with fault(cmd.scenario, self.shop, self.client, self.home):
                        self.phase = "fault"
                        self.fault_end = time.monotonic() + cmd.duration
                        with suppress(TimeoutError):
                            await asyncio.wait_for(self.release.wait(), 1)
                        if not self.release.is_set():
                            await self.diagnose("fault")
                        with suppress(TimeoutError):
                            await asyncio.wait_for(
                                self.release.wait(), max(0, self.fault_end - time.monotonic())
                            )
                        self.phase = "recovery"
                await asyncio.sleep(0.55)
                await self.diagnose("recovery")
        finally:
            self.phase = "idle"
            self.fault_end = 0

    def stop(self):
        self.release.set()
        if self.evaluator:
            self.evaluator.stop.set()
        if "traffic" in self.tasks:
            self.tasks["traffic"].cancel()

    def command(self, c):
        a = c.action
        busy = HTTPException(409, "当前任务尚未结束，请先停止或等待恢复。")
        if a in ("stop", "shutdown"):
            self.stop()
            if a == "shutdown":
                self.exit.set()
            return
        if self.exit.is_set():
            raise busy
        if a == "stop-traffic":
            if "traffic" in self.tasks:
                self.tasks["traffic"].cancel()
            return
        if a == "recover":
            self.release.set()
            return
        if "evaluate" in self.tasks or a in self.tasks:
            raise busy
        if a == "traffic":
            if c.profile not in PROFILES:
                raise HTTPException(422, "未知流量模式")
            self.profile = c.profile
            self.load_result = None
            self.load_end = time.monotonic() + c.duration

            async def run():
                try:
                    self.load_result = await simulate(
                        self.client, c.profile, c.users, c.duration, c.rps, 42
                    )
                finally:
                    self.load_end = 0

            self.launch(a, run)
        elif a == "fault":
            if "diagnose" in self.tasks:
                raise busy
            if c.scenario not in SCENARIOS or not 4 <= c.duration <= 120:
                raise HTTPException(422, "请使用指定场景，持续 4 至 120 秒。")
            self.release.clear()
            self.scenario = c.scenario
            self.launch(a, lambda: self.experiment(c))
        elif a == "diagnose":
            self.launch(a, lambda: self.diagnose("manual"))
        elif a == "evaluate":
            if self.tasks:
                raise busy
            if c.scenario not in (*SCENARIOS, "all") or not 4 <= c.duration <= 30:
                raise HTTPException(422, "请选择评测场景，持续 4 至 30 秒。")
            self.evaluator = Evaluation(c.scenario, c.rounds, c.duration)
            self.launch(
                a, lambda: self.evaluator.execute(self.shop, self.client, self.agent, self.home)
            )


def create_dashboard(board):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local(request: Request, call_next):
        h = request.headers
        if h.get("host") != HOST or (
            request.url.path != "/"
            and h.get("sec-fetch-site", "none") not in ("none", "same-origin")
        ):
            return Response(status_code=403)
        if request.method != "GET" and (
            h.get("origin") != "http://" + HOST
            or not secrets.compare_digest(h.get("x-lab-key", "").encode(), board.secret.encode())
        ):
            return Response(status_code=403)
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        result.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
        )
        result.headers["X-Content-Type-Options"] = "nosniff"
        return result

    @app.get("/")
    async def index():
        return HTMLResponse(
            (WEB / "index.html").read_text(encoding="utf8").replace("__KEY__", board.secret)
        )

    @app.get("/favicon.ico")
    async def icon():
        return Response(status_code=204)

    @app.get("/lab.css")
    async def css():
        return Response((WEB / "lab.css").read_bytes(), media_type="text/css")

    @app.get("/lab.js")
    async def js():
        return Response((WEB / "lab.js").read_bytes(), media_type="text/javascript")

    @app.get("/state")
    async def state():
        return board.state()

    @app.post("/command")
    async def command(c: Command):
        board.command(c)
        return {"accepted": True}

    @app.get("/reports/{identifier}")
    async def report(identifier: str, format: Literal["json", "csv"] = "json"):
        if not re.fullmatch("[a-f0-9]{32}", identifier):
            raise HTTPException(404)
        p = ARCHIVE / (identifier + ".json")
        if not p.is_file():
            raise HTTPException(404)
        raw = p.read_bytes()
        if format == "csv":
            return Response(
                csv_report(json.loads(raw)),
                media_type="text/csv",
                headers={"Content-Disposition": f"attachment; filename=shoplab-{identifier}.csv"},
            )
        return Response(raw, media_type="application/json")

    return app


async def launch(shop, client, agent, home):
    board = Dashboard(shop, client, agent, home)
    with socket.socket() as sock:
        sock.bind((runtime.HOST, 28000))
        async with serve(create_dashboard(board), sock, "off"):
            monitor = asyncio.create_task(board.monitor())
            try:
                print("ShopLab http://" + HOST + "/", flush=True)
                await board.exit.wait()
            finally:
                board.stop()
                await asyncio.gather(*list(board.tasks.values()), return_exceptions=True)
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
