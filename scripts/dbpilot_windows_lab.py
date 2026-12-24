"""Windows smoke test. Launch only ephemeral servers bound to loopback."""

import asyncio
import os
import secrets
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from app.config.settings import Settings
from app.infra.live import CONNECTIONS, LATENCY, LOCKS, MEMORY, POOL, LiveProbes
from scripts.dbpilot_live_demo import run


def main():
    if sys.platform != "win32":
        raise SystemExit("Use compose.lab.yml on non-Windows hosts")
    mysql = shutil.which("mysqld")
    redis = shutil.which(os.environ.get("DBPILOT_REDIS_EXE", "redis-server"))
    if not mysql or not redis:
        raise SystemExit("Add mysqld to PATH and set DBPILOT_REDIS_EXE to redis-server.exe")
    Path("data/local").mkdir(exist_ok=True, parents=True)

    def free():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def stop(p):
        if p.poll() is None:
            sp.run(
                ["taskkill.exe", "/T", "/F", "/PID", str(p.pid)],
                capture_output=True,
                creationflags=sp.CREATE_NO_WINDOW,
            )
            p.wait(timeout=12)

    def launch(args, port):
        log = stack.enter_context(open(tmp / (str(port) + ".log"), "wb"))
        proc = sp.Popen(args, creationflags=sp.CREATE_NO_WINDOW, cwd=tmp, stdout=log, stderr=log)
        stack.callback(stop, proc)
        for _ in range(160):
            if proc.poll() is not None:
                raise RuntimeError("Temporary server exited during startup")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    return proc
            except OSError:
                time.sleep(0.15)
        raise RuntimeError("startup timeout")

    async def verify():
        await run(settings)
        p = LiveProbes(settings)
        import aiomysql
        from redis.asyncio import Redis

        client = Redis(host="127.0.0.1", port=rp, password=redis_password)
        try:
            baseline = await p.read(MEMORY)
            await client.set("m3-private-test-key", "m3-private-test-value", px=350)
            fetching = asyncio.create_task(p.read(MEMORY))
            await asyncio.sleep(0.42)
            await client.get("m3-private-test-key")
            during = await fetching
            after = await p.read(MEMORY)
            samples = [o.values["expired_delta"] for o in (baseline, during, after)]
            print("Redis expirations:", samples)
            assert samples == [0, 1, 0]
            summary = await p.read(LATENCY)
            assert summary.values["entries"] > 0 and "m3-private" not in summary.model_dump_json()
        finally:
            await client.aclose()

        async def connect():
            return await aiomysql.connect(
                host="127.0.0.1", port=mp, user="fixture", password=fixture_password, db="lab"
            )

        first = await connect()
        second = await connect()
        try:
            async with first.cursor() as c1, second.cursor() as c2:
                initial = await p.read(LOCKS)
                await c1.execute("UPDATE testrow SET val=val+1 WHERE id=1")
                waiter = asyncio.create_task(c2.execute("UPDATE testrow SET val=val+1 WHERE id=1"))
                await asyncio.sleep(0.3)
                locked = await p.read(LOCKS)
                await first.rollback()
                await asyncio.wait_for(waiter, 3)
                await second.rollback()
                recovered = await p.read(LOCKS)
                counts = [o.values["wait_edges"] for o in (initial, locked, recovered)]
                print("MySQL lock edges:", counts)
                assert counts == [0, 1, 0]
        finally:
            first.close()
            second.close()
        assert (await p.read(POOL)).status == "unavailable"
        stop(red)
        assert (await p.read(MEMORY)).status == "unavailable"
        stop(my)
        time.sleep(2)
        assert (await p.read(CONNECTIONS)).status == "unavailable"
        print("All three outage checks passed")

    with ExitStack() as stack:
        tmp = Path(
            stack.enter_context(tempfile.TemporaryDirectory(dir=Path("data/local").resolve()))
        )
        ports = set()
        while len(ports) < 3:
            ports.add(free())
        mp, rp, pp = ports
        pw = secrets.token_hex(24)
        fixture_password = secrets.token_hex(24)
        redis_password = secrets.token_hex(24)
        base = Path(mysql).parent.parent
        cmd = [
            str(base / "bin/mysqld.exe"),
            "--no-defaults",
            "--basedir=" + str(base),
            "--datadir=" + str(tmp / "mysql"),
            "--secure-file-priv=NULL",
            "--innodb-buffer-pool-size=32M",
            "--console",
        ]
        start = sp.run(
            cmd + ["--initialize-insecure"],
            cwd=tmp,
            creationflags=sp.CREATE_NO_WINDOW,
            capture_output=True,
        )
        if start.returncode:
            raise RuntimeError(start.stderr[-600:])
        init = tmp / "init.sql"
        init.write_text(
            "ALTER USER 'root'@'localhost' IDENTIFIED BY '"
            + secrets.token_hex(24)
            + "';\nCREATE USER 'dbpilot'@'127.0.0.1' IDENTIFIED BY '"
            + pw
            + "';\nGRANT SELECT ON performance_schema.global_status TO 'dbpilot'@'127.0.0.1';\nGRANT SELECT ON performance_schema.data_lock_waits TO 'dbpilot'@'127.0.0.1';\n"
        )
        with init.open("a") as fp:
            fp.write(
                "CREATE DATABASE lab;\nCREATE TABLE lab.testrow (id INT PRIMARY KEY,val INT);\nINSERT INTO lab.testrow VALUES (1,1);\nCREATE USER 'fixture'@'127.0.0.1' IDENTIFIED BY '"
                + fixture_password
                + "';\nGRANT SELECT,UPDATE ON lab.testrow TO 'fixture'@'127.0.0.1';\n"
            )
        my = launch(
            cmd
            + [
                "--bind-address=127.0.0.1",
                "--skip-name-resolve",
                "--mysqlx=0",
                "--port=" + str(mp),
                "--init-file=" + str(init),
            ],
            mp,
        )
        cfg = tmp / "test.conf"
        cfg.write_text(
            f'bind 127.0.0.1\nport {rp}\nrequirepass {redis_password}\nsave ""\nappendonly no\nslowlog-log-slower-than 0\n'
        )
        red = launch([redis, str(cfg)], rp)
        settings = Settings(
            _env_file=None,
            dbpilot_index_dir=str(tmp / "idx"),
            dbpilot_qdrant_url="",
            dbpilot_backend="offline",
            domain="dbpilot",
            dbpilot_live=True,
            dbpilot_live_token=secrets.token_hex(32),
            dbpilot_mysql_password=pw,
            dbpilot_redis_password=redis_password,
            dbpilot_redis_user="",
            dbpilot_mysql_port=mp,
            dbpilot_pool_port=pp,
            dbpilot_redis_port=rp,
            dbpilot_sample_ms=600,
            database_url="sqlite+aiosqlite:///:memory:",
            log_level="WARNING",
        )
        asyncio.run(verify())


if __name__ == "__main__":
    main()
