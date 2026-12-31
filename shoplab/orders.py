"""Order state transitions. Each write runs in one InnoDB transaction."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter()
Id = Annotated[int, Field(gt=0, le=9223372036854775807)]
Key = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,40}$")]


class Line(BaseModel):
    product_id: Id
    quantity: int = Field(ge=1, le=100)


class Actor(BaseModel):
    user_id: Id


class CartItem(Line, Actor):
    pass


class Payment(Actor):
    request_id: Key


class Checkout(Payment):
    items: list[Line] = Field(min_length=1, max_length=20)


async def require_user(c, uid):
    await c.execute("SELECT id FROM users WHERE id=%s", (uid,))
    if not await c.fetchone():
        raise HTTPException(404, "Unknown user")


async def one_order(c, oid, uid, lock=False):
    await c.execute(
        "SELECT * FROM orders WHERE id=%s AND user_id=%s" + (" FOR UPDATE" if lock else ""),
        (oid, uid),
    )
    order = await c.fetchone()
    if not order:
        raise HTTPException(404, "Order not found")
    await c.execute(
        "SELECT product_id,quantity,unit_price FROM order_items WHERE order_id=%s ORDER BY product_id",
        (oid,),
    )
    order["items"] = await c.fetchall() or []
    return order


@router.get("/orders")
async def history(request: Request, user_id: Id, limit: int = 20, before: Id | None = None):
    async with request.app.state.shop.cursor() as c:
        await c.execute(
            """SELECT * FROM orders WHERE user_id=%s AND id<%s
            ORDER BY id DESC LIMIT %s""",
            (user_id, before or 2**63 - 1, max(1, min(100, limit))),
        )
        return await c.fetchall() or []


@router.get("/orders/{order_id}")
async def detail(request: Request, order_id: Id, user_id: Id):
    async with request.app.state.shop.cursor() as c:
        return await one_order(c, order_id, user_id)


@router.post("/orders")
async def create(request: Request, body: Checkout):
    lines = {line.product_id: line.quantity for line in body.items}
    if len(lines) != len(body.items):
        raise HTTPException(422, "Duplicate product")
    shop = request.app.state.shop
    async with shop.cursor(write=True) as c:
        await require_user(c, body.user_id)
        ids = sorted(lines)
        marks = ",".join(["%s"] * len(ids))
        await c.execute(
            f"SELECT id,price FROM products WHERE id IN ({marks}) AND status='active'", ids
        )
        prices = {p["id"]: p["price"] for p in await c.fetchall()}
        if len(prices) != len(ids):
            raise HTTPException(404, "Product unavailable")
        amount = sum(prices[i] * lines[i] for i in ids)
        # Unique order_no serializes retries before inventory is touched.
        await c.execute(
            """INSERT INTO orders(order_no,user_id,total_amount,status,created_at)
            VALUES(%s,%s,%s,'pending',NOW()) ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)""",
            ("api-" + body.request_id, body.user_id, amount),
        )
        oid = c.lastrowid
        if not c.rowcount:
            prior = await one_order(c, oid, body.user_id, True)
            if {item["product_id"]: item["quantity"] for item in prior["items"]} != lines:
                raise HTTPException(409, "Request ID already used for different items")
            return prior
        for i in ids:
            qty = lines[i]
            async with shop.track(shop.updates, i):
                await c.execute(
                    "UPDATE inventory SET stock=stock-%s WHERE product_id=%s AND stock>=%s",
                    (qty, i, qty),
                )
            if not c.rowcount:
                raise HTTPException(409, "Insufficient inventory")
            await c.execute("INSERT INTO order_items VALUES(%s,%s,%s,%s)", (oid, i, qty, prices[i]))
            await c.execute(
                "INSERT INTO inventory_logs VALUES(%s,%s,'reserve',%s,NOW())", (oid, i, -qty)
            )
        order = await one_order(c, oid, body.user_id)
    shop.events["orders"] += 1
    return order


@router.post("/orders/{order_id}/pay")
async def pay(request: Request, order_id: Id, body: Payment):
    shop = request.app.state.shop
    async with shop.cursor(write=True) as c:
        order = await one_order(c, order_id, body.user_id, True)
        number = "api-" + body.request_id
        if order["status"] == "paid":
            await c.execute(
                "SELECT id FROM payments WHERE order_id=%s AND payment_no=%s", (order_id, number)
            )
            if await c.fetchone():
                return order
        if order["status"] != "pending":
            raise HTTPException(409, "Order cannot be paid")
        await c.execute(
            """INSERT INTO payments(payment_no,order_id,amount,paid_at)
            VALUES(%s,%s,%s,NOW())""",
            (number, order_id, order["total_amount"]),
        )
        await c.execute("UPDATE orders SET status='paid' WHERE id=%s", (order_id,))
        order["status"] = "paid"
    shop.events["payments"] += 1
    return order


@router.post("/orders/{order_id}/cancel")
async def cancel(request: Request, order_id: Id, body: Actor):
    shop = request.app.state.shop
    async with shop.cursor(write=True) as c:
        order = await one_order(c, order_id, body.user_id, True)
        if order["status"] == "cancelled":
            return order
        if order["status"] != "pending":
            raise HTTPException(409, "Order cannot be cancelled")
        for line in order["items"]:
            pid, qty = line["product_id"], line["quantity"]
            await c.execute("UPDATE inventory SET stock=stock+%s WHERE product_id=%s", (qty, pid))
            await c.execute(
                "INSERT INTO inventory_logs VALUES(%s,%s,'release',%s,NOW())", (order_id, pid, qty)
            )
        await c.execute("UPDATE orders SET status='cancelled' WHERE id=%s", (order_id,))
        order["status"] = "cancelled"
    shop.events["cancellations"] += 1
    return order
