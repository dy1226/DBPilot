"""Small instrumented local application using a real two-connection MySQL pool."""

from contextlib import asynccontextmanager

import aiomysql
import uvicorn
from fastapi import FastAPI, Request

from app.config.settings import Settings


class LabPool:
    def __init__(self, pool):
        self.pool = pool
        self.waiters = 0

    @asynccontextmanager
    async def acquire(self):
        self.waiters += 1
        try:
            conn = await self.pool.acquire()
        finally:
            self.waiters -= 1
        try:
            yield conn
        finally:
            self.pool.release(conn)

    def summary(self):
        return {
            "active": self.pool.size - self.pool.freesize,
            "limit": self.pool.maxsize,
            "waiters": self.waiters,
        }


def create_pool_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        pool = await aiomysql.create_pool(
            host="127.0.0.1",
            port=settings.dbpilot_mysql_port,
            user="dbpilot",
            password=settings.dbpilot_mysql_password.get_secret_value(),
            minsize=2,
            maxsize=2,
            autocommit=True,
            connect_timeout=3,
        )
        app.state.lab = LabPool(pool)
        try:
            yield
        finally:
            pool.close()
            await pool.wait_closed()

    app = FastAPI(lifespan=lifespan)

    @app.get("/pool")
    async def metrics(request: Request):
        return request.app.state.lab.summary()

    return app


def main():
    settings = Settings()
    uvicorn.run(
        create_pool_app(settings),
        host="127.0.0.1",
        port=settings.dbpilot_pool_port,
        access_log=False,
    )


if __name__ == "__main__":
    main()
