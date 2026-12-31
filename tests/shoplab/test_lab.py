import os
import socket
from collections import Counter
from datetime import datetime
from decimal import Decimal

import pytest

pytest.importorskip("pymysql")
from shoplab import runtime, seed, verify  # noqa: E402


def test_reproducible_batch():
    args = (1, 1000, 500, datetime(2026, 1, 1), 42)
    rows = seed.batch(*args)
    assert rows == seed.batch(*args)
    orders, items, payments, logs = rows
    assert list(map(len, rows)) == [1000, 3000, 800, 3300]
    assert len({(o, p) for o, p, *_ in items}) == 3000
    totals = Counter()
    changes = Counter()
    for o, _p, qty, amount in items:
        totals[o] += qty * Decimal(amount)
    for o, p, _, delta, _time in logs:
        changes[o, p] += delta
    states = {o: s for o, _, _, _, s, _time in orders}
    assert all(totals[o] == Decimal(amount) for o, _, _, amount, *_ in orders)
    assert all(changes[o, p] == (0 if states[o] == "cancelled" else -qty) for o, p, qty, _ in items)
    assert {o for _, _, o, *_ in payments} == {
        o for o, s in states.items() if s in {"paid", "completed"}
    }
    assert 0.75 < sum(p <= 100 for _, p, *_ in items) / len(items) < 0.85


def test_reset_needs_confirmation(monkeypatch):
    from shoplab.cli import main

    monkeypatch.setattr("sys.argv", ["shoplab", "reset"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2


@pytest.mark.skipif(
    os.getenv("SHOPLAB_TEST_WINDOWS") != "1", reason="opt-in local database processes"
)
def test_windows_lifecycle(tmp_path, monkeypatch):
    home = tmp_path / "isolated"
    with socket.socket() as a, socket.socket() as b:
        for s, attr in [(a, "MYSQL"), (b, "REDIS")]:
            s.bind((runtime.HOST, 0))
            monkeypatch.setattr(runtime, attr, s.getsockname()[1])
    for module in (runtime, verify):
        monkeypatch.setattr(module, "HOME", home)
    for module in (seed, verify):
        monkeypatch.setattr(module, "PLAN", home / "seed.json")
    monkeypatch.setattr(runtime, "KEYS", home / "credentials.json")
    runtime.init()
    try:
        original = seed.batch

        def interrupt(first, *args):
            if first > 1000:
                raise InterruptedError
            return original(first, *args)

        monkeypatch.setattr(seed, "batch", interrupt)
        with pytest.raises(InterruptedError):
            seed.seed("mini", 42)
        monkeypatch.setattr(seed, "batch", original)
        with pytest.raises(RuntimeError, match="Different seed"):
            seed.seed("mini", 43)
        seed.seed("mini", 42)
        runtime.stop()
        runtime.start()
        seed.seed("mini", 42)
        verify.verify()
        assert seed.warmup() == 100
        with runtime.connect("dbpilot") as db, db.cursor() as c:
            with pytest.raises(runtime.pymysql.MySQLError) as denied:
                c.execute("SELECT * FROM shoplab.orders LIMIT 1")
            assert denied.value.args[0] == 1142
        seed.reset_data()
        with runtime.connect() as db, db.cursor() as c:
            assert sum(verify.counts(c).values()) == 0
        assert not runtime.cache().exists("shoplab:product:1")
    finally:
        runtime.stop()
