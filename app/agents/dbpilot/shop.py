"""Cross-component evidence. Experiment controls and labels never enter this module."""

import re

from app.infra.live import APP, CONNECTIONS, GUIDES, LOCKS, MEMORY, POOL, RECENT, SHOP, WORK
from app.providers.dbpilot_intent import ALIAS, CHANGE, HISTORY
from app.schemas.diagnosis import Diagnosis

TASK = "商城下单慢，请联合诊断"
COMPARE = {
    "connected": (CONNECTIONS, "实例连接数"),
    "waiters": (POOL, "排队人数"),
    "wait_edges": (LOCKS, "锁等待"),
    "slow_queries": (WORK, "慢查询"),
    "handler_read_rnd_next": (WORK, "顺序读"),
    "expired_delta": (MEMORY, "缓存过期"),
    "evicted_delta": (MEMORY, "缓存淘汰"),
    "entries": (RECENT, "新增慢日志样本"),
    "misses": (APP, "回源"),
    "cache_errors": (APP, "缓存错误"),
    "overlap": (APP, "同键并发回源"),
    "not_found": (APP, "回源未找到"),
    "requests_avg_ms": (APP, "平均耗时(ms)"),
}
SOPS = {
    "mysql_connections": "mysql",
    "mysql_locks": "mysql",
    "redis_memory": "redis",
    "redis_latency": "redis",
}


def symptom(q):
    q = q.lower()
    return bool(
        re.search(
            r"下单|商城|订单|商品|库存|购物车|秒杀|支付|慢\s*sql|慢查询|缓存雪崩|缓存击穿|缓存穿透|联合诊断",
            q,
        )
        and re.search(r"慢|超时|卡|延迟|异常|失败|报错|故障|诊断|排查|雪崩|击穿|穿透|阻塞|竞争", q)
        and not (
            CHANGE.search(q)
            or HISTORY.search(q)
            or ALIAS.search(q.replace("orders-lab", ""))
            or re.search(r"是什么|原理|教程|如何模拟|复现|注入|生产环境|执行命令|https?://", q)
        )
    )


def evaluate_shop(case, rows, previous=None):
    by = {r.tool: r for r in rows}
    data = {k: r.values for k, r in by.items() if r.status == "ok"}
    missing = [k for k in GUIDES[SHOP] if k not in data]
    db, pool, lock, work, mem, slow, app = [data.get(k, {}) for k in GUIDES[SHOP]]
    finding = "insufficient"
    summary = "部分采样不可用，无法判断当前原因。"
    step = "核对服务可达性、观测权限与采样窗口。"
    events = app.get("requests", 0)
    wait = pool.get("waiters", 0)
    edges = lock.get("wait_edges", 0)
    miss = app.get("misses", 0)
    expired = mem.get("expired_delta", 0)
    evicted = mem.get("evicted_delta", 0)
    scan = work.get("handler_read_rnd_next", 0)
    pressure = db and db["limit"] and db["connected"] * 10 >= db["limit"] * 9
    full = pool and pool["limit"] and pool["active"] == pool["limit"] and wait
    if edges:
        if app.get("same_product", 0) >= 2:
            finding, summary, step = (
                "hot_inventory",
                "多个请求同时更新同一商品库存，且出现行锁等待。",
                "检查热点商品的库存事务持锁时长与锁顺序。",
            )
        else:
            finding, summary, step = (
                "lock_wait",
                "检测到 InnoDB 行锁等待。",
                "核对阻塞事务及提交路径，锁等待本身无法证明死锁。",
            )
        if wait:
            summary += "连接池也在排队，先检查阻塞事务。"
    elif pressure:
        finding, summary, step = (
            "connection_pressure",
            "MySQL 连接占用已达九成。",
            "按来源核对连接和拒绝计数，接近上限不代表已拒绝请求。",
        )
    elif (
        full and db and not db["rejected_delta"] and lock and not work.get("innodb_row_lock_waits")
    ):
        finding, summary, step = (
            "pool_wait",
            "应用池已满且存在排队，实例仍有余量。",
            "检查借用时长与连接归还路径。",
        )
    elif app.get("cache_errors") and all(
        by.get(k) and by[k].status == "unavailable" for k in (MEMORY, RECENT)
    ):
        finding, summary, step = (
            "redis_unavailable",
            "应用缓存访问报错，两个 Redis 探针均不可达。",
            "检查缓存进程与连接路径，并关注 MySQL 回源压力。",
        )
    elif work.get("slow_queries", 0) and scan >= 5000:
        finding, summary, step = (
            "slow_sql",
            "窗口内同时出现慢查询和大量顺序读。",
            "核对慢查询摘要及执行计划，实例计数无法定位到单条 SQL。",
        )
    elif scan >= 20000 and work.get("select_scan", 0) >= 2:
        finding, summary, step = (
            "full_scan",
            "观察到高频全表扫描和大量顺序读。",
            "核对过滤条件及索引使用情况，不能据此断定缺失索引。",
        )
    elif evicted:
        finding, summary, step = (
            "eviction",
            "Redis 正在淘汰缓存。",
            "检查内存上限、淘汰策略和热点数据占用。",
        )
    elif app.get("not_found", 0) >= 3 and app["not_found"] * 2 >= miss:
        finding, summary, step = (
            "cache_penetration",
            "多数缓存未命中回源后仍查不到商品，疑似缓存穿透。",
            "核对无效商品请求，评估短期空值缓存。",
        )
    elif expired >= 10 and miss >= 5 and work.get("questions", 0) >= 5:
        finding, summary, step = (
            "cache_avalanche",
            "缓存集中到期、商品回源和 MySQL 查询在同一窗口出现，疑似缓存雪崩。",
            "核对 TTL 分布、回源峰值和基线。",
        )
    elif app.get("overlap", 0) >= 3 and miss and mem and not app.get("cache_errors"):
        finding, summary, step = (
            "cache_breakdown",
            "同一商品出现并发回源，疑似热点缓存击穿。",
            "核对热点键失效时序，评估合并同键请求。",
        )
    elif slow.get("entries", 0) and slow["max_us"] >= 500:
        finding, summary, step = (
            "slow_commands",
            "采样窗口内新增 Redis 慢命令。",
            "对齐命令耗时和应用请求延迟，单凭慢日志不能判定因果。",
        )
    elif (
        not missing
        and events
        and not app["errors"]
        and not app["cache_errors"]
        and not wait
        and not db["rejected_delta"]
        and not work["slow_queries"]
        and not work["innodb_row_lock_waits"]
    ):
        finding, summary, step = (
            "no_signal",
            "本次有业务流量，未发现上述异常信号。",
            "持续观察同等负载下的延迟和错误率。",
        )
    elif not events and not missing:
        missing.append("采样窗口内已完成的业务请求")
        summary = "本次没有完成的业务请求，无法验证业务恢复。"
    elif not missing:
        missing.append("可归因的异常证据")
    report = Diagnosis(
        source="live",
        target=case.target,
        start=case.start,
        end=case.end,
        observations=rows,
        finding=finding,
        missing=missing,
        confidence="unknown"
        if finding == "insufficient"
        else (
            "observed"
            if finding
            in ("no_signal", "lock_wait", "slow_commands", "connection_pressure", "eviction")
            else "likely"
        ),
        next_step=step,
    )
    lines = ["【商城联合采样】" + summary]
    if app:
        lines.append(
            f"请求 {events} 次，错误 {app['errors']} 次，商品回源 {miss} 次，缓存访问异常 {app['cache_errors']} 次。"
        )
        if events:
            lines.append(f"平均响应 {app['requests_avg_ms']} ms。")
        if app.get("p95_upper_ms"):
            lines.append(f"响应 P95 不超过 {app['p95_upper_ms']} ms。")
        elif app.get("p95_over_3000"):
            lines.append("响应 P95 超过 3000 ms。")
        if app.get("checkout"):
            lines.append(
                f"完成下单请求 {app['checkout']} 次，平均耗时 {app['checkout_avg_ms']} ms。"
            )
    if db and pool:
        lines.append(
            f"MySQL 连接 {db['connected']}/{db['limit']}，应用池 {pool['active']}/{pool['limit']}，排队 {wait}。"
        )
    if lock:
        lines.append(f"锁等待 {edges} 条。")
    if work:
        lines.append(
            f"语句 {work['questions']} 次，慢查询 {work['slow_queries']} 次，顺序读 {scan} 次。"
        )
        if work.get("digest_id") and finding in ("slow_sql", "full_scan"):
            lines.append(
                f"本窗口平均耗时最高的已采集指纹 {work['digest_id']:012x}，执行 {work['executions']} 次，"
                f"平均 {work['avg_us']} μs，检查 {work['examined']} 行，返回 {work['sent']} 行，无索引执行 {work['no_index']} 次。"
            )
        if work.get("long_transactions"):
            lines.append(
                f"活跃超一秒的事务 {work['long_transactions']} 个，最长 {work['longest_ms']} ms。"
            )
    if mem:
        lines.append(f"Redis 过期 {expired}，淘汰 {evicted}。")
    if slow:
        lines.append(f"新增慢日志样本 {slow['entries']} 条。")
    if missing:
        lines.append("缺少" + "、".join(missing) + "。")
    if previous:
        lines.append(f"第 {previous.turn} 轮结论为 {previous.finding}，本次重新采样为 {finding}。")
        for key, (unit, title) in COMPARE.items():
            if (
                key in previous.metrics
                and key in data.get(unit, {})
                and (unit != APP or events)
                and previous.metrics[key] != data[unit][key]
            ):
                lines.append(f"{title} {previous.metrics[key]} → {data[unit][key]}。")
    return report, "".join(lines) + step
