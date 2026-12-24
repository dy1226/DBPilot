"""Make decisions solely from observed values and window availability."""

from app.schemas.diagnosis import Diagnosis, Observation, ReplayId, Scenario


def evaluate(
    replay_id: ReplayId, case: Scenario, observations: list[Observation]
) -> tuple[Diagnosis, str]:
    metrics = {o.tool: o.values for o in observations if o.status == "ok"}
    missing = []
    if case.start is None or case.start >= case.end:
        missing.append("有效故障时间窗口")
    report = Diagnosis(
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
    if case.component == "redis":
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
            else:
                missing.append("故障时序和应用取连接耗时")
    report.missing = missing
    if not missing:
        report.confidence = "likely"
    else:
        summary += "缺少" + "、".join(missing) + "。"
    return report, f"【模拟回放 {replay_id} · {case.target}】{summary}{report.next_step}"
