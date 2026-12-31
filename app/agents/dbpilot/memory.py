"""Resolve follow-ups against server-created, session-scoped evidence only."""

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from app.agents.dbpilot.assistant import Assistant, measure, safe_question
from app.agents.dbpilot.metrics import FIELDS
from app.agents.dbpilot.shop import COMPARE, TASK, symptom
from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.enums import IntentLabel, RetrievalStrategy
from app.core.security import mask_pii
from app.core.time import utcnow
from app.infra.live import APP, SHOP
from app.providers.dbpilot_intent import ALIAS, CHANGE, HISTORY, METRICS, rules
from app.schemas.agent import IntentResult
from app.schemas.memory import Checkpoint, MemoryInfo, Snapshot

# Canonical tasks contain no quoted user input or credentials.
METRIC_TASKS = {
    "connected": "查 MySQL 连接数",
    "waiters": "查 MySQL 连接池等待人数",
    "wait_edges": "查 MySQL 锁等待数",
    "evicted_keys": "查 Redis 淘汰数",
    "expired_keys": "查 Redis 过期数",
    "entries": "查 Redis 慢日志数量",
}
TASKS = {
    SHOP: TASK,
    "mysql_connections": "MySQL 连接超时，帮我分析原因",
    "mysql_locks": "MySQL 锁等待，帮我分析原因",
    "redis_latency": "Redis 延迟高，帮我分析原因",
    "redis_memory": "Redis 缓存命中率下降，帮我分析原因",
}
ADVICE = {
    "pool_wait": "先看应用从借出到归还连接花了多久，再逐一核对慢事务、异常分支和连接归还记录。仅凭池满和排队不能确认连接泄漏。",
    "instance_limit": "先按连接来源定位峰值，再对照新增拒绝与并发请求的时间，判断是否有单一应用占用了过多连接。",
    "both_saturated": "对齐实例拒绝和应用池排队的时间线，找出先出现饱和的一侧。",
    "lock_wait": "先核对阻塞事务的开始时间和提交路径，再查看被阻塞的请求。锁等待本身不能证明死锁。",
    "eviction": "先对照内存水位与淘汰策略，再检查热点键访问分布。淘汰与自然过期需要分开统计。",
    "slow_commands": "把慢日志时间与客户端延迟峰值对齐，核对命令类别和数据规模。单凭慢日志无法确认这次变慢的原因。",
    "expiration": "先核对 TTL 分布和未命中变化，确认是否有一批键集中到期。",
}
REPEAT = re.compile(
    r"^(?:那|请|帮我|那就|麻烦)?(?:再|重新|现在再|再帮我|再次)(?:帮我)?(?:查|测|检查|采样|诊断|分析|看看|跑|看)(?:一下|一次|一遍|一遍看看|下|看)?(?:吧|呢|结果)?[。？！?]*$"
)
CHOICE = re.compile(r"^(?:用|选|选择|切换到)?\s*(?:回放|场景)?\s*([a-f])(?:吧|试试)?[。！]*$", re.I)
HINT = re.compile(
    "那|刚才|上次|之前|刚刚|前面|这个|这种|它|继续|接下来|下一步|怎么解决|怎么办|如何处理|为什么|依据|证据|再查|重查|慢\\s*sql|连接泄漏|连接泄露|慢查询|缺什么|还缺|解释一下|怎么排查|总结|还有呢|如何解决|怎么处理|怎么办|回顾|汇总|第.{1,3}轮|查了哪些|哪几个探针|相比|对比",
    re.I,
)


class Followup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["advice", "explain", "missing", "summary", "clarify"]


def load(raw: str, settings: Settings) -> Checkpoint:
    now = utcnow()
    if raw and settings.dbpilot_memory:
        try:
            saved = Checkpoint.model_validate_json(raw)
            if 0 <= (now - saved.updated).total_seconds() < settings.dbpilot_memory_ttl:
                return saved
        except ValidationError:
            pass
    return Checkpoint(version="m8", updated=now)


def remember(state: AgentState, settings: Settings) -> str:
    ctx = state["context"]
    info = state["memory"]
    ctx.turn = info.turn
    ctx.updated = utcnow()
    ctx.recent = (ctx.recent + [info.action])[-settings.dbpilot_memory_window :]
    d = state.get("diagnosis")
    component = state.get("component")
    if d and component:
        ctx.component = "mysql" if component == "mysql" else "redis"
        ctx.target_id = state.get("target_id")
        ctx.replay_id = d.replay_id
        ctx.pending = ctx.topic = ""
        metric = state.get("metric")
        guide = d.agent.steps[0].guide if d.agent and d.agent.steps else state.get("guide")
        repeat = (
            METRIC_TASKS[metric]
            if metric
            else TASKS[guide or ("mysql_connections" if component == "mysql" else "redis_memory")]
        )
        if d.agent and len(d.agent.steps) > 1 and component == "redis":
            repeat = "Redis 命中率下降且变慢，分析延迟"
        values = {o.tool: o.values for o in d.observations if o.status == "ok"}
        # Counters require the same valid window as a fresh metric read.
        metrics = {
            name: values[tool][field]
            for name, (tool, field, _) in FIELDS.items()
            if field in values.get(tool, {})
            and (not field.endswith("_delta") or (d.start and d.start < d.end))
        }
        if guide == SHOP:
            metrics.update(
                {
                    k: values[unit][k]
                    for k, (unit, _) in COMPARE.items()
                    if k in values.get(unit, {}) and (unit != APP or values[unit].get("requests"))
                }
            )
        snap = Snapshot(
            metrics=metrics,
            turn=ctx.turn,
            captured=utcnow(),
            end=d.end,
            finding=d.finding,
            metric=metric,
            evidence=state["local_answer"][:600],
            missing=d.missing,
            next_step=d.next_step,
            tools=[o.tool for o in d.observations],
            checks=[step.summary for step in d.agent.steps] if d.agent else [],
            references=state.get("citations", [])[:6],
            repeat=repeat,
        )
        ctx.snapshots = (ctx.snapshots + [snap])[-settings.dbpilot_memory_window :]
    elif state.get("strategy") == RetrievalStrategy.SINGLE and state.get("citations") and component:
        ctx.component = "mysql" if component == "mysql" else "redis"
        ctx.target_id = state.get("target_id")
        ctx.replay_id = state.get("replay_id")
        ctx.topic = state["citations"][0].title[:120]
        ctx.pending = ""
        ctx.snapshots = []
    elif state.get("pending_task"):
        ctx.pending = state["pending_task"]
        ctx.component = "mysql" if component == "mysql" else "redis"
    return ctx.model_dump_json()


def reply(text: str, snap: Snapshot | None = None) -> dict:
    return {
        "final_answer": text,
        "strategy": RetrievalStrategy.DIRECT,
        "intent": IntentResult(
            label=IntentLabel.KNOWLEDGE_QA if snap else IntentLabel.CLARIFICATION,
            confidence=1,
            prompt_version="memory-v1",
        ),
        "citations": snap.references if snap else [],
    }


def explain(action: str, snap: Snapshot, component: str) -> str:
    if action == "checks":
        return (
            "只读检查："
            + "、".join(snap.tools)
            + "。\n"
            + "\n".join(snap.checks or [snap.evidence])
        )
    if action == "missing":
        return (
            "还缺少" + "、".join(snap.missing) + "。"
            if snap.missing
            else "这条判断所需的基础指标已齐全。进一步验证时，" + snap.next_step
        )
    if action == "hypothesis":
        if snap.repeat == TASK:
            return snap.evidence + "慢查询和接口变慢同时出现，也需要通过请求链路进一步核实。"
        if component == "redis":
            return (
                "Redis 慢日志不能证明 MySQL 慢 SQL。需要同一故障窗口的数据库慢查询记录和请求链路。"
            )
        return (
            "慢 SQL 可能延长连接持有时间，导致应用池排队，也可能与长事务有关。"
            "当前没有 MySQL 慢查询探针，无法确认。请对照同一时间窗口的慢查询摘要、事务时长和连接归还记录。"
        )
    if action == "leak":
        return "仅凭当前记录不能判断连接泄漏。请检查请求结束后连接是否归还，以及空闲时活跃连接数能否回落。"
    if action == "advice":
        if snap.missing:
            return "先补齐" + "、".join(snap.missing) + "。" + snap.next_step
        return ADVICE.get(snap.finding, snap.next_step)
    return snap.evidence


class Conversation:
    def __init__(self, assistant: Assistant):
        self.assistant = assistant
        self.settings = assistant.settings

    async def resolve(self, state: AgentState) -> dict:
        ctx = state["context"]
        info = state["memory"]
        result = await self._resolve(state, ctx, info)
        return {
            "context": ctx,
            "memory": info,
            "llm": state["llm"],
            "token_usage": state["token_usage"],
            "latency": state["latency"],
            **result,
        }

    async def _resolve(self, state: AgentState, ctx: Checkpoint, info: MemoryInfo) -> dict:
        q = state["user_query"].strip().lower()
        key = state.get("replay_id")
        target = state.get("target_id")
        if not self.settings.dbpilot_memory:
            info.action = "disabled"
            return {}
        choice = CHOICE.fullmatch(q)
        if choice and ctx.pending and not target:
            chosen = choice[1].upper()
            if key and chosen != key:
                return reply("文字中的场景与所选回放不一致，请重新选择。")
            info.action = "complete"
            return {"user_query": ctx.pending, "replay_id": chosen}
        if not ctx.turn:
            if (
                state.get("summary")
                and (REPEAT.fullmatch(q) or HINT.search(q))
                and not CHANGE.search(q)
                and not rules(q).component
            ):
                info.expired = True
                info.action = "expired"
                return reply("上次会话的上下文已失效。请重新提供组件、目标和问题。")
            return {}
        route = rules(q)
        if target == "orders-lab" and self.settings.dbpilot_shoplab and self.settings.dbpilot_agent:
            if (
                ctx.target_id == target
                and ctx.snapshots
                and ctx.snapshots[-1].repeat == TASK
                and re.fullmatch(
                    r"(?:那|现在|目前|那现在)?(?:是否|已经)?恢复(?:正常)?(?:了吗|了没|了么|吗|没)[？?。]*",
                    q,
                )
            ):
                info.action = "refresh"
                info.referenced_turn = ctx.snapshots[-1].turn
                return {"user_query": TASK}
            if symptom(q) and ctx.target_id == target:
                return {}
        if (
            ctx.target_id != target
            or (key and ctx.replay_id and key != ctx.replay_id)
            or (route.component and ctx.component and route.component != ctx.component)
        ):
            info.scope_changed = True
            ctx.snapshots.clear()
            ctx.topic = ctx.pending = ""
            ctx.component = ctx.replay_id = ctx.target_id = None
            ctx.recent = []
            if (
                target == "orders-lab"
                and self.settings.dbpilot_shoplab
                and self.settings.dbpilot_agent
                and symptom(q)
            ):
                return {}
            if HINT.search(q) and not route.component and not CHANGE.search(q):
                return reply("已切换诊断范围，请先说明新目标的故障或指标。")
            return {}
        if (
            not ctx.component
            or CHANGE.search(q)
            or ALIAS.search(q)
            or ("mysql" in q and "redis" in q)
            or HISTORY.search(q.replace("上次", ""))
            or route.window_minutes
        ):
            return {}
        component = ctx.component
        inherit = {"replay_id": ctx.replay_id} if ctx.replay_id and not key else {}
        if ctx.pending and key and re.fullmatch(r"(继续|开始分析|就这个|开始|用这个)[。！]*", q):
            info.action = "complete"
            return {"user_query": ctx.pending}
        if not ctx.snapshots:
            if ctx.topic and HINT.search(q):
                info.action = "topic"
                return {"user_query": f"{component} {ctx.topic} {q} 解释"}
            return {}
        snap = ctx.snapshots[-1]
        if REPEAT.fullmatch(q) or q in ("重查", "重新采样", "刷新", "再来一次"):
            info.action = "refresh"
            info.referenced_turn = snap.turn
            return {"user_query": snap.repeat, **inherit}
        if re.fullmatch(
            r"[那再请帮我继续一下查看排检查有无没是否还的，, ]{1,24}(?:锁等待|慢日志)(?:呢|吗|情况|吧)?[。？！?]*",
            q,
        ):
            if "锁等待" in q and component == "mysql":
                info.action = "query"
                return {"user_query": TASKS["mysql_locks"], **inherit}
            if "慢日志" in q and component == "redis":
                info.action = "query"
                return {"user_query": TASKS["redis_latency"], **inherit}
        # An explicit new problem must not be mistaken for a request to explain old evidence.
        if (
            route.component
            and route.intent == "fault_diagnosis"
            and not re.search(
                "刚才|之前|上次|依据|证据|泄漏|慢\\s*sql|怎么解决|下一步|怎么办|怎么处理", q
            )
        ):
            if inherit:
                info.action = "query"
            return inherit
        # Explicit new reads go through the original authorization, retrieval and tool nodes.
        if (
            not re.search("刚才|前面|上次|之前|刚刚|第.{1,3}轮", q)
            and re.search("查|看|多少|几条|读取|显示|给我|现在|呢", q)
            and not re.search("原因|怎么|为什么|依据|排查|异常", q)
            and any(re.search(pattern, q) for pattern in METRICS.values())
        ):
            info.action = "query"
            return {"user_query": f"查 {component} {q}", **inherit}
        if not HINT.search(q):
            if (
                not key
                and inherit
                and route.component == component
                and route.intent in ("fault_diagnosis", "metric_query")
            ):
                info.action = "query"
                return inherit
            return {}
        recalled = [name for name, pattern in METRICS.items() if re.search(pattern, q)]
        if (
            len(recalled) == 1
            and re.search("上次|刚才|之前|前面|刚刚|第.{1,3}轮", q)
            and not re.search("为什么|怎么|依据|证据", q)
        ):
            action = "recall"
        elif re.search("慢\\s*sql|慢查询", q):
            action = "hypothesis"
        elif "泄漏" in q or "泄露" in q:
            action = "leak"
        elif re.search("缺|不足|还需要|补充", q):
            action = "missing"
        elif re.search(
            "怎么办|怎么.*解决|怎么.*处理|下一步|如何.*解决|如何.*处理|接下来|建议|怎么排查|继续排查",
            q,
        ):
            action = "advice"
        elif re.search("查了哪些|检查过程|探针|哪些工具", q):
            action = "checks"
        elif re.search("总结|回顾|之前的结果|对比|汇总|相比", q):
            action = "summary"
        elif re.search("为什么|依据|证据|刚才|上次|解释|前面|第.{1,3}轮", q):
            action = "explain"
        elif route.intent in ("clarification", "out_of_scope", "knowledge_qa"):
            action = await self.semantic(state, ctx)
        else:
            return {}
        if action == "clarify":
            info.action = "clarify"
            return reply("你想了解上轮的判断依据、缺少的证据，还是下一步排查建议？")
        if action in ("advice", "hypothesis", "leak", "missing", "checks") or "诊断" in q:
            snap = next((s for s in reversed(ctx.snapshots) if not s.metric), snap)
        if action == "recall":
            snap = next(
                (s for s in reversed(ctx.snapshots) if FIELDS[recalled[0]][0] in s.tools), snap
            )
        asked_turn = re.search(r"第\s*([0-9]{1,5}|[一二三四五六七八九])\s*轮", q)
        if asked_turn:
            n = asked_turn[1]
            turn = int(n) if n.isdigit() else "一二三四五六七八九".index(n) + 1
            match = next((s for s in ctx.snapshots if s.turn == turn), None)
            if not match:
                info.action = "clarify"
                return reply("记忆窗口中没有这一轮的诊断或指标，请重新查询。")
            snap = match
        info.action = action
        info.referenced_turn = snap.turn
        info.observed_at = snap.end

        def expired(s: Snapshot) -> bool:
            age = (utcnow() - (s.end if target else s.captured)).total_seconds()
            return age < -5 or age > (
                self.settings.dbpilot_observation_ttl
                if target
                else self.settings.dbpilot_memory_ttl
            )

        if expired(snap):
            info.expired = True
            return reply("上轮观测已过期。请发送「再查一次」获取新的观测。")
        source = f"实时记录 {target}" if target else f"回放 {ctx.replay_id}"
        if action == "summary":
            valid = [s for s in ctx.snapshots if not expired(s)]
            text = "\n".join(f"第 {s.turn} 轮 · {s.evidence}" for s in valid)
            result = reply(f"【{source} · 对话回顾】\n{text}", snap)
            result["citations"] = list(
                {c.chunk_id: c for s in valid for c in s.references}.values()
            )
            return result
        if action == "recall":
            field = recalled[0]
            title = FIELDS[field][2].removeprefix("当前")
            value = snap.metrics.get(field)
            detail = (
                f"该次记录的{title}为 {value}。"
                if value is not None
                else f"该次记录没有有效的{title}，请重新查询。"
            )
        else:
            detail = explain(action, snap, component)
        return reply(f"【{source} · 引用第 {snap.turn} 轮，未重新采样】\n{detail}", snap)

    async def semantic(self, state: AgentState, ctx: Checkpoint) -> str:
        client = self.assistant.client
        if not client or not safe_question(state, self.settings):
            return "clarify"
        data = {
            "message": mask_pii(state["user_query"]),
            "recent": ctx.recent,
            "findings": [s.finding for s in ctx.snapshots],
        }
        async with measure(state, "memory", self.settings) as usage:
            result = await client.generate(
                [
                    {
                        "role": "system",
                        "content": '只分类追问。仅输出一个 JSON 对象，例如 {"action":"advice"}。唯一字段 action 的取值为 advice（询问下一步、优先事项）、explain（依据）、missing（缺失证据）、summary（回顾）、clarify（其他）。不得生成命令或解释。',
                    },
                    {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
                ],
                max_tokens=256,
                response_format={"type": "json_object"},
            )
            usage.prompt_tokens = result.usage.prompt_tokens
            usage.completion_tokens = result.usage.completion_tokens
            usage.total_tokens = result.usage.total_tokens
            return Followup.model_validate_json(result.content).action
        return "clarify"
