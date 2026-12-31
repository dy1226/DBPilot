"""Make decisions solely from observed values and window availability."""

from app.core.ids import new_id
from app.infra.live import LATENCY, LOCKS
from app.schemas.diagnosis import Diagnosis, Observation, ReplayId, Scenario


def evaluate(
    replay_id: ReplayId | None, case: Scenario, observations: list[Observation], guide: str = ""
) -> tuple[Diagnosis, str]:
    metrics = {o.tool: o.values for o in observations if o.status == "ok"}
    missing = []
    if guide not in ("mysql_locks", "redis_latency") and (
        case.start is None or case.start >= case.end
    ):
        missing.append("有效故障时间窗口")
    report = Diagnosis(
        source="live" if replay_id is None else "replay",
        run_id=new_id("run_") if replay_id is None else None,
        replay_id=replay_id,
        target=case.target,
        start=case.start,
        end=case.end,
        observations=observations,
        finding="insufficient",
        confidence="unknown",
        missing=[],
        next_step="补充同一故障窗口内的观测，暂不判定根因。",
    )
    summary = "证据不足，无法确定原因。"
    live = replay_id is None
    if guide == "mysql_locks":
        locks = metrics.get(LOCKS, {})
        if "wait_edges" not in locks:
            missing.append("当前锁等待关系")
        elif locks["wait_edges"]:
            report.finding = "lock_wait"
            summary = (
                f"当前存在 {locks['wait_edges']} 条等待关系，涉及 {locks['blockers']} 个阻塞事务。"
            )
            report.next_step = "核对事务持锁时间与提交路径。等待关系不能单独证明死锁。"
        else:
            report.finding = "no_signal"
            summary = "当前快照未发现 InnoDB 数据锁等待。"
            report.next_step = "若故障已结束，需要核对历史等待或死锁记录。"
    elif guide == "redis_latency":
        slow = metrics.get(LATENCY, {})
        if slow.get("entries"):
            report.finding = "slow_commands"
            summary = f"最近 {slow['entries']} 条慢日志最长耗时 {slow['max_us']} 微秒。"
            report.next_step = "核对记录时间与客户端延迟，已有慢日志不代表本次故障根因。"
        elif any(o.status == "empty" for o in observations):
            report.finding = "no_signal"
            summary = "当前未保留慢日志。"
            report.next_step = "核对阈值、保留条数及网络时延，不能排除历史慢命令。"
        else:
            missing.append("Redis 慢日志摘要")
    elif case.component == "redis":
        data = metrics.get("redis.memory_summary", {})
        if not {"evicted_delta", "expired_delta"} <= data.keys():
            missing.append("淘汰和自然过期计数增量")
        if not missing:
            evicted, expired = data["evicted_delta"], data["expired_delta"]
            summary = f"窗口内淘汰 {evicted} 个键，自然过期 {expired} 个键。"
            if evicted > 0:
                report.finding = "eviction"
                summary += "内存淘汰可能影响命中率。"
                report.next_step = "核对内存水位、淘汰策略和热点变化。"
            elif (live or guide == "redis_memory") and expired:
                report.finding = "expiration"
                report.next_step = "检查 TTL 分布和未命中变化，过期不等同于容量淘汰。"
            elif live or guide == "redis_memory":
                report.finding = "no_signal"
                report.next_step = "本窗口未观察到过期或淘汰，请核对访问分布。"
            else:
                missing.append("命中率变化与访问分布")
    else:
        db = metrics.get("mysql.connection_summary", {})
        pool = metrics.get("app.pool_summary", {})
        if not {"connected", "rejected_delta"} <= db.keys() or not db.get("limit"):
            missing.append("实例连接水位和达到上限的拒绝计数增量")
        if not {"active", "waiters"} <= pool.keys() or not pool.get("limit"):
            missing.append("应用池活跃数、上限和等待人数")
        if not missing:
            full = db["connected"] >= db["limit"] and db["rejected_delta"] > 0
            waiting = pool["active"] >= pool["limit"] and pool["waiters"] > 0
            summary = (
                f"实例连接 {db['connected']}/{db['limit']}，因达到上限拒绝 {db['rejected_delta']} 次。"
                f"应用池活跃 {pool['active']}/{pool['limit']}，等待者 {pool['waiters']}。"
            )
            if full and waiting:
                report.finding = "both_saturated"
                summary += "两侧同时饱和，不能确定先后。"
                report.next_step = "对齐两侧采样时间，定位先出现的瓶颈。"
            elif full:
                report.finding = "instance_limit"
                summary += "MySQL 实例连接数达到上限。"
                report.next_step = "按来源核对连接占用，检查近期并发变化。"
            elif waiting and db["connected"] < db["limit"] and db["rejected_delta"] == 0:
                report.finding = "pool_wait"
                summary += "更可能是应用连接池耗尽，尚不能断言连接泄漏。"
                report.next_step = "检查连接持有时长、慢事务和归还路径。"
            elif (
                (live or guide == "mysql_connections")
                and db["connected"] < db["limit"]
                and not db["rejected_delta"]
                and not pool["waiters"]
            ):
                report.finding = "no_signal"
                report.next_step = "本次未发现连接拒绝或池等待，不能排除历史峰值。"
            else:
                missing.append("故障时序和应用取连接耗时")
    report.missing = missing
    if not missing:
        report.confidence = "likely"
    else:
        summary += "缺少" + "、".join(missing) + "。"
    if report.finding in ("no_signal", "slow_commands", "lock_wait", "expiration"):
        report.confidence = "observed"
    if live:
        return report, f"【本地实时采样 · {case.target}】{summary}{report.next_step}"
    return report, f"【模拟回放 {replay_id} · {case.target}】{summary}{report.next_step}"
