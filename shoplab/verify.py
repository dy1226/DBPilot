import asyncio
import json

from .runtime import HOME, cache, connect
from .seed import PLAN, SCALES, TABLES

CHECKS = {
    "order_totals": """SELECT COUNT(*) FROM orders o LEFT JOIN
 (SELECT order_id,COUNT(*) n,SUM(quantity*unit_price) total FROM order_items GROUP BY order_id) t
 ON t.order_id=o.id WHERE t.n IS NULL OR (o.order_no LIKE 'SL%' AND t.n<>3)
 OR t.total<>o.total_amount""",
    "payments": """SELECT COUNT(*) FROM orders o LEFT JOIN
 (SELECT order_id,COUNT(*) n,SUM(amount) total,MIN(paid_at) paid FROM payments GROUP BY order_id) t
 ON t.order_id=o.id WHERE IF(o.status IN ('paid','completed'),
 t.n IS NULL OR t.n<>1 OR t.total<>o.total_amount OR t.paid<o.created_at,t.n IS NOT NULL)""",
    "movements": """SELECT COUNT(*) FROM order_items i JOIN orders o ON o.id=i.order_id
 LEFT JOIN inventory_logs a ON a.order_id=i.order_id AND a.product_id=i.product_id AND a.action='reserve'
 LEFT JOIN inventory_logs b ON b.order_id=i.order_id AND b.product_id=i.product_id AND b.action='release'
 WHERE a.delta IS NULL OR a.delta<>-CAST(i.quantity AS SIGNED)
 OR IF(o.status='cancelled',b.delta IS NULL OR b.delta<>i.quantity,b.delta IS NOT NULL)""",
    "stock": """SELECT COUNT(*) FROM inventory i LEFT JOIN
 (SELECT product_id,SUM(delta) d FROM inventory_logs GROUP BY product_id) l USING(product_id)
 WHERE i.stock<>i.initial_stock+COALESCE(l.d,0)""",
}


def counts(c):
    result = {}
    for table in TABLES:
        c.execute(f"SELECT COUNT(*) FROM {table}")
        result[table] = c.fetchone()[0]
    return result


async def probes():
    from dotenv import dotenv_values

    from app.config.settings import Settings
    from app.infra.live import CONNECTIONS, LATENCY, LOCKS, MEMORY, LiveProbes

    cfg = {k.lower(): v for k, v in dotenv_values(HOME / "live.env").items()}
    probe = LiveProbes(Settings(_env_file=None, domain="dbpilot", **cfg))
    results = await asyncio.gather(
        *(probe.read(name) for name in (CONNECTIONS, LOCKS, MEMORY, LATENCY))
    )
    for item in results:
        print(item.tool, item.status, item.values)
    return all(
        item.status == "ok" or (item.tool == LATENCY and item.status == "empty") for item in results
    )


def verify():
    n = SCALES[json.loads(PLAN.read_text())["scale"]]
    p = min(n // 20, 100000)
    expected = dict(
        zip(TABLES, [n // 10, 100, p, p, n, n * 3, n * 8 // 10, n * 33 // 10], strict=True)
    )
    with connect("shop_app") as db, db.cursor() as c:
        db.begin()
        actual = counts(c)
        c.execute("SELECT COUNT(*) FROM orders WHERE order_no LIKE 'SL%'")
        seed_orders = c.fetchone()[0]
        sizes_ok = seed_orders == n and all(
            actual[t] >= size
            if t in {"orders", "order_items", "payments", "inventory_logs"}
            else actual[t] == size
            for t, size in expected.items()
        )
        print(actual)
        errors = {}
        for name, query in CHECKS.items():
            c.execute(query)
            errors[name] = c.fetchone()[0]
        print("Mismatches:", errors)
    if not (cache().ping() and asyncio.run(probes()) and sizes_ok and not any(errors.values())):
        raise RuntimeError("ShopLab verification failed")
    print("Verified")
