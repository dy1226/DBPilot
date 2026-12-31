"""Persistent, loopback-only Windows lab. Never use installed service defaults."""

import json
import os
import secrets
import shutil
import socket
import subprocess as sp
import time
from pathlib import Path

import pymysql
import redis

HOME = Path(__file__).resolve().parents[1] / "data/local/shoplab"
KEYS = HOME / "credentials.json"
HOST = "127.0.0.1"
MYSQL, REDIS = 13306, 16379
MAX_CONNECTIONS = 151
EXTENDED_OBSERVER = False
ROLES = ("shop_app", "shop_seed", "shop_experiment", "dbpilot", "shop_control")


def keys():
    return json.loads(KEYS.read_text())


def connect(user="shop_seed"):
    db = pymysql.connect(
        host=HOST,
        port=MYSQL,
        user=user,
        password=keys()[user],
        database="shoplab" if user.startswith("shop_") and user != "shop_control" else None,
        autocommit=True,
        connect_timeout=3,
        charset="utf8mb4",
    )
    with db.cursor() as c:
        c.execute("SELECT @@datadir")
        if Path(c.fetchone()[0]).resolve() != (HOME / "mysql").resolve():
            db.close()
            raise RuntimeError("Unexpected MySQL data directory")
    return db


def cache():
    client = redis.Redis(
        host=HOST, port=REDIS, password=keys()["redis"], socket_timeout=5, decode_responses=True
    )
    if Path(client.config_get("dir")["dir"]).resolve() != HOME.resolve():
        raise RuntimeError("Unexpected Redis directory")
    return client


def online(port):
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((HOST, port)) == 0


def check(port):
    if port == MYSQL:
        connect("shop_control").close()
    else:
        cache().ping()


def executable(name, env):
    exe = shutil.which(os.getenv(env, name))
    if not exe:
        raise RuntimeError(f"Set {env} to the full path of {name}.exe")
    return exe


def mysql_args():
    exe = executable("mysqld", "SHOPLAB_MYSQL_EXE")
    return [
        exe,
        "--no-defaults",
        f"--basedir={Path(exe).parent.parent}",
        f"--datadir={HOME/'mysql'}",
        "--secure-file-priv=NULL",
        "--local-infile=OFF",
        "--innodb-buffer-pool-size=256M",
        "--skip-log-bin",
        "--console",
    ]


def provision():
    cfg = keys()
    init = HOME / "bootstrap.sql"
    lines = [
        f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{cfg['root']}';",
        "CREATE DATABASE IF NOT EXISTS shoplab CHARACTER SET utf8mb4;",
    ]
    for user in ROLES:
        lines.append(f"CREATE USER IF NOT EXISTS '{user}'@'{HOST}' IDENTIFIED BY '{cfg[user]}';")
    for table in ("global_status", "data_lock_waits"):
        lines.append(f"GRANT SELECT ON performance_schema.{table} TO 'dbpilot'@'{HOST}';")
    if EXTENDED_OBSERVER:
        lines.extend(
            [
                "GRANT SELECT (SCHEMA_NAME,DIGEST,COUNT_STAR,SUM_TIMER_WAIT,SUM_ROWS_EXAMINED,"
                "SUM_ROWS_SENT,SUM_NO_INDEX_USED) ON performance_schema.events_statements_summary_by_digest "
                f"TO 'dbpilot'@'{HOST}';",
                "GRANT SELECT (STATE,TIMER_WAIT) ON performance_schema.events_transactions_current "
                f"TO 'dbpilot'@'{HOST}';",
            ]
        )
    lines.extend(
        [
            f"GRANT SHUTDOWN ON *.* TO 'shop_control'@'{HOST}';",
            f"GRANT CREATE, REFERENCES, SELECT, INSERT, UPDATE, DELETE ON shoplab.* TO 'shop_seed'@'{HOST}';",
            f"GRANT SELECT,INSERT,UPDATE,DELETE ON shoplab.* TO 'shop_app'@'{HOST}';",
            f"GRANT SELECT ON shoplab.* TO 'shop_experiment'@'{HOST}';",
        ]
    )
    init.write_text("\n".join(lines) + "\n", encoding="ascii")
    return init


def launch(port, args):
    with (HOME / f"{port}.log").open("ab") as log:
        process = sp.Popen(
            args,
            cwd=HOME,
            stdin=sp.DEVNULL,
            stdout=log,
            stderr=log,
            creationflags=sp.CREATE_NO_WINDOW,
        )
    for _ in range(240):
        if process.poll() is not None:
            break
        if online(port):
            check(port)
            return
        time.sleep(0.25)
    raise RuntimeError(f"Startup failed, see {HOME}/{port}.log")


def start():
    if not KEYS.exists():
        raise RuntimeError("Run init first")
    for port in (MYSQL, REDIS):
        if online(port):
            check(port)
    if not online(MYSQL):
        args = mysql_args() + [
            "--bind-address=127.0.0.1",
            "--skip-name-resolve",
            "--mysqlx=0",
            f"--port={MYSQL}",
            f"--max-connections={MAX_CONNECTIONS}",
            "--performance-schema=ON",
        ]
        marker = HOME / "provisioned"
        if not marker.exists():
            init = provision()
            args.append(f"--init-file={init}")
        launch(MYSQL, args)
        if not marker.exists():
            connect().close()
            connect("dbpilot").close()
            marker.touch()
            init.unlink()
    if not online(REDIS):
        exe = (
            executable("redis-server", "DBPILOT_REDIS_EXE")
            if os.getenv("DBPILOT_REDIS_EXE")
            else keys()["redis_exe"]
        )
        launch(REDIS, [exe, "redis.conf"])


def init():
    if not KEYS.exists():
        if any(online(p) for p in (MYSQL, REDIS)) or (HOME.exists() and any(HOME.iterdir())):
            raise RuntimeError("ShopLab ports or directory already in use")
        mysql_args()
        exe = executable("redis-server", "DBPILOT_REDIS_EXE")
        HOME.mkdir(parents=True, exist_ok=True)
        cfg = {user: secrets.token_hex(32) for user in (*ROLES, "root", "redis", "token")}
        cfg["redis_exe"] = exe
        KEYS.write_text(json.dumps(cfg, indent=2))
    cfg = keys()
    if not (HOME / "mysql").exists():
        with (HOME / "initialize.log").open("ab") as log:
            sp.run(
                mysql_args() + ["--initialize-insecure"],
                cwd=HOME,
                stdout=log,
                stderr=log,
                check=True,
                creationflags=sp.CREATE_NO_WINDOW,
            )
    (HOME / "redis.conf").write_text(
        f"bind {HOST}\nport {REDIS}\nrequirepass {cfg['redis']}\n"
        'save ""\nappendonly no\nmaxmemory 128mb\nmaxmemory-policy allkeys-lru\n'
    )
    (HOME / "live.env").write_text(
        f"DBPILOT_LIVE=true\nDBPILOT_LIVE_TOKEN={cfg['token']}\n"
        f"DBPILOT_MYSQL_PORT={MYSQL}\nDBPILOT_MYSQL_PASSWORD={cfg['dbpilot']}\n"
        f"DBPILOT_REDIS_PORT={REDIS}\nDBPILOT_REDIS_USER=\nDBPILOT_REDIS_PASSWORD={cfg['redis']}\n"
    )
    start()
    with connect() as db, db.cursor() as c:
        for sql in Path(__file__).with_name("schema.sql").read_text(encoding="utf8").split(";"):
            if sql.strip():
                c.execute(sql)


def stop():
    if online(REDIS):
        cache().shutdown(nosave=True)
    if online(MYSQL):
        with connect("shop_control") as db, db.cursor() as c:
            c.execute("SHUTDOWN")
    for _ in range(100):
        if not online(MYSQL) and not online(REDIS) and not list((HOME / "mysql").glob("*.pid")):
            return
        time.sleep(0.2)
    raise RuntimeError("Shutdown timeout")
