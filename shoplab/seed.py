"""Deterministic batches with MySQL transaction boundaries as checkpoints."""

import json
import random
from datetime import datetime, timedelta

from .runtime import HOME, cache, connect

SCALES = {"mini": 10000, "small": 100000, "standard": 1000000, "large": 5000000}
BATCH = 1000
PLAN = HOME / "seed.json"
GOODS = (
    "无线耳机",
    "机械键盘",
    "智能手表",
    "游戏鼠标",
    "显示器",
    "移动电源",
    "运动鞋",
    "双肩包",
    "咖啡机",
    "台灯",
)
BRANDS = ("云帆", "青禾", "北辰", "星野", "远山", "海棠", "流光", "松风", "飞羽", "清泉")
TABLES = (
    "users",
    "categories",
    "products",
    "inventory",
    "orders",
    "order_items",
    "payments",
    "inventory_logs",
)


def price(i, seed):
    return 990 + (i * 7919 + seed) % 120000


def money(cents):
    return f"{cents//100}.{cents%100:02d}"


def catalog(c, users, products, anchor, seed):
    c.executemany(
        "INSERT INTO categories VALUES(%s,%s)",
        [(i, f"{BRANDS[(i-1)//10]}·{GOODS[(i-1)%10]}") for i in range(1, 101)],
    )
    for start in range(1, users + 1, BATCH):
        c.executemany(
            "INSERT INTO users VALUES(%s,%s,%s,%s)",
            [
                (
                    i,
                    f"user{i}@example.invalid",
                    f"会员{i:06}",
                    anchor - timedelta(days=181 + i % 365),
                )
                for i in range(start, start + BATCH)
            ],
        )
    for start in range(1, products + 1, BATCH):
        c.executemany(
            "INSERT INTO products(id,category_id,name,price) VALUES(%s,%s,%s,%s)",
            [
                (
                    i,
                    (i - 1) % 100 + 1,
                    f"{BRANDS[((i-1)%100)//10]}{GOODS[(i-1)%10]} M{i}",
                    money(price(i, seed)),
                )
                for i in range(start, min(products + 1, start + BATCH))
            ],
        )
    c.execute("INSERT INTO inventory SELECT id,10000,10000 FROM products")


def batch(first, users, products, anchor, seed):
    rng = random.Random(f"{seed}:{first}")
    orders, items, payments, logs = [], [], [], []
    hot = products // 5
    states = ["paid"] * 30 + ["completed"] * 50 + ["cancelled"] * 10 + ["pending"] * 10
    for i in range(first, first + BATCH):
        if (i - first) % 100 == 0:
            rng.shuffle(states)
        status = states[(i - first) % 100]
        user = rng.randint(1, users // 10 if rng.random() < 0.3 else users)
        days = rng.randrange(180) if status != "pending" else 0
        hour = rng.randrange(18, 24) if rng.random() < 0.5 else rng.randrange(24)
        created = (
            anchor - timedelta(days=days + 1) + timedelta(hours=hour, seconds=rng.randrange(3600))
        )
        if status == "pending":
            created = anchor - timedelta(seconds=rng.randint(1, 1800))
        total = 0
        chosen = set()
        while len(chosen) < 3:
            p = rng.randint(1, hot) if rng.random() < 0.8 else rng.randint(hot + 1, products)
            if p in chosen:
                continue
            chosen.add(p)
            qty = rng.randint(1, 3)
            cents = price(p, seed)
            total += qty * cents
            items.append((i, p, qty, money(cents)))
            logs.append((i, p, "reserve", -qty, created))
            if status == "cancelled":
                logs.append((i, p, "release", qty, created + timedelta(minutes=10)))
        orders.append((i, f"SL{i:012}", user, money(total), status, created))
        if status in ("paid", "completed"):
            payments.append((i, f"PAY{i:012}", i, money(total), created + timedelta(seconds=30)))
    return orders, items, payments, logs


def seed(scale, number):
    count = SCALES[scale]
    users, products = count // 10, min(100000, count // 20)
    with connect() as db, db.cursor() as c:
        c.execute("SELECT GET_LOCK('shoplab.seed',0)")
        if c.fetchone()[0] != 1:
            raise RuntimeError("Seeder already running")
        if not PLAN.exists():
            c.execute("SELECT COUNT(*) FROM users")
            if c.fetchone()[0]:
                raise RuntimeError("Existing data without seed manifest")
            PLAN.write_text(
                json.dumps(dict(scale=scale, seed=number, anchor=datetime.now().date().isoformat()))
            )
        plan = json.loads(PLAN.read_text())
        if (plan["scale"], plan["seed"]) != (scale, number):
            raise RuntimeError("Different seed or scale. Reset explicitly before changing dataset.")
        anchor = datetime.fromisoformat(plan["anchor"])
        c.execute("SELECT COUNT(*),COALESCE(MAX(id),0) FROM orders")
        done, last = c.fetchone()
        if done != last or done % BATCH or done > count:
            raise RuntimeError("Unexpected order checkpoint")
        c.execute("SELECT COUNT(*) FROM users")
        if not c.fetchone()[0]:
            db.begin()
            catalog(c, users, products, anchor, number)
            db.commit()
        for first in range(done + 1, count + 1, BATCH):
            rows = batch(first, users, products, anchor, number)
            db.begin()
            for table, values in zip(
                ("orders", "order_items", "payments", "inventory_logs"), rows, strict=True
            ):
                slots = ",".join(["%s"] * len(values[0]))
                c.executemany(f"INSERT INTO {table} VALUES ({slots})", values)
            c.execute(
                """UPDATE inventory i JOIN
                    (SELECT product_id,SUM(delta) AS change_qty FROM inventory_logs
                     WHERE order_id BETWEEN %s AND %s GROUP BY product_id) b
                    USING(product_id) SET i.stock=i.stock+b.change_qty""",
                (first, first + BATCH - 1),
            )
            db.commit()
            print(f"{first+BATCH-1}/{count}", flush=True)


def warmup():
    with connect("shop_app") as db, db.cursor() as c, cache() as client:
        c.execute("SELECT COUNT(*) FROM products")
        n = c.fetchone()[0] // 5
        c.execute("SELECT id,name,price,category_id FROM products ORDER BY id LIMIT %s", (n,))
        pipe = client.pipeline(transaction=False)
        for i, name, amount, category in c:
            pipe.set(
                f"shoplab:product:{i}",
                json.dumps(
                    dict(id=i, name=name, price=str(amount), category_id=category),
                    ensure_ascii=False,
                ),
                ex=3600 + i % 600,
            )
        return sum(pipe.execute())


def reset_data():
    with connect() as db, db.cursor() as c, cache() as client:
        c.execute("SELECT GET_LOCK('shoplab.seed',0)")
        if c.fetchone()[0] != 1:
            raise RuntimeError("Seeder already running")
        db.begin()
        for table in reversed(TABLES):
            c.execute(f"DELETE FROM {table}")
        pipe = client.pipeline(transaction=False)
        for pattern in ("shoplab:product:*", "shoplab:cart:*", "shoplab:hot"):
            for key in client.scan_iter(pattern, count=500):
                pipe.delete(key)
        pipe.execute()
        db.commit()
        PLAN.unlink()
