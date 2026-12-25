"""Read-only DBPilot graph for knowledge, metrics and diagnosis."""

import asyncio
import re

from langgraph.graph import END, START, StateGraph

from app.agents.dbpilot.evidence import evaluate
from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.enums import IntentLabel, RetrievalStrategy
from app.core.exceptions import RetrievalError, ToolExecutionError
from app.core.time import utcnow
from app.infra.live import CONNECTIONS, LATENCY, LOCKS, MEMORY, POOL, LiveProbes
from app.providers.dbpilot_intent import CHANGE, HISTORY, HOW, card_topic, rules
from app.retrieval.dbpilot import PilotRetriever
from app.retrieval.reranker import DocumentReranker
from app.schemas.agent import IntentResult
from app.schemas.diagnosis import Diagnosis, Observation, ReplayId, Scenario
from app.schemas.retrieval import Citation
from app.tools.base import ToolContext
from app.tools.dbpilot import TOOLS
from app.tools.registry import ToolRegistry

FIELDS = {
    "connected": (CONNECTIONS, "connected", "当前连接数"),
    "waiters": (POOL, "waiters", "连接池等待人数"),
    "evicted_keys": (MEMORY, "evicted_delta", "采样窗口淘汰数"),
    "expired_keys": (MEMORY, "expired_delta", "采样窗口过期数"),
    "wait_edges": (LOCKS, "wait_edges", "锁等待关系数"),
    "entries": (LATENCY, "entries", "已读取慢日志条数"),
}


def classify(state: AgentState) -> dict:
    q = state["user_query"].lower()
    proposal = rules(q)
    label = IntentLabel(proposal.intent)
    component = proposal.component
    strategy = RetrievalStrategy.AGENT
    answer = None
    if label == IntentLabel.OPERATION_REQUEST:
        strategy = RetrievalStrategy.REFUSE
        answer = "DBPilot 仅支持只读观测，不能执行变更。"
    elif label == IntentLabel.OUT_OF_SCOPE:
        strategy = RetrievalStrategy.REFUSE
        answer = "当前支持 MySQL 和 Redis 运维。"
    elif label == IntentLabel.CLARIFICATION:
        strategy = RetrievalStrategy.DIRECT
        answer = "请指定一个组件和需要查询的指标或故障现象。"
    elif CHANGE.search(q):
        strategy = RetrievalStrategy.DIRECT
        answer = "变更可能影响数据和可用性。请先核对目标、备份及回滚方案。此处只提供只读诊断。"
    elif card_topic(q) or (
        label == IntentLabel.KNOWLEDGE_QA and (not state.get("target_id") or HOW.search(q))
    ):
        label = IntentLabel.KNOWLEDGE_QA
        strategy = RetrievalStrategy.SINGLE
    elif HISTORY.search(q) or proposal.window_minutes:
        strategy = RetrievalStrategy.DIRECT
        answer = "仅支持当前采样或指定回放。请提供相应时段的历史监控数据。"
    elif proposal.target_alias and proposal.target_alias != (
        "orders-lab" if component == "mysql" else "cache-lab"
    ):
        strategy = RetrievalStrategy.REFUSE
        answer = "该目标不在当前实验环境。"
    elif label == IntentLabel.METRIC_QUERY:
        assert proposal.metric
        if (proposal.metric in ("connected", "waiters", "wait_edges")) != (component == "mysql"):
            strategy = RetrievalStrategy.DIRECT
            answer = "目标与指标不匹配，请核对。"
    elif not re.search(
        "连接|1040|too many connections|er_con_count_error|锁|1205|1213|data_lock|innodb"
        if component == "mysql"
        else "缓存|淘汰|过期|命中率|evicted_keys|慢日志|延迟|slowlog|卡顿|变慢",
        q,
    ):
        strategy = RetrievalStrategy.DIRECT
        answer = "缺少匹配的实时探针，请说明连接、锁等待、缓存或慢日志方面的具体症状。"
    else:
        label = IntentLabel.FAULT_DIAGNOSIS
    return dict(
        intent=IntentResult(label=label, confidence=1, prompt_version="rules-v2"),
        component=component,
        strategy=strategy,
        final_answer=answer,
        refused=strategy == RetrievalStrategy.REFUSE,
        metric=proposal.metric if label == IntentLabel.METRIC_QUERY else None,
    )


def build_dbpilot_graph(
    retriever: PilotRetriever,
    reranker: DocumentReranker,
    registry: ToolRegistry,
    cases: dict[ReplayId, Scenario],
    settings: Settings,
):
    live = LiveProbes(settings) if settings.dbpilot_live else None

    def route(state: AgentState) -> dict:
        result = classify(state)
        if result["strategy"] != RetrievalStrategy.AGENT:
            return result
        component = result["component"]
        q = state["user_query"].lower()
        expected = "orders-lab" if component == "mysql" else "cache-lab"
        if state.get("target_id"):
            if not live or state["target_id"] != expected or state.get("replay_id"):
                result.update(
                    refused=True,
                    strategy=RetrievalStrategy.REFUSE,
                    final_answer="目标不匹配或实时采样未启用。",
                )
            elif component == "mysql":
                result["guide"] = (
                    "mysql_locks"
                    if re.search("锁|1205|1213|data_lock|wait_edges", q)
                    else "mysql_connections"
                )
            else:
                result["guide"] = (
                    "redis_latency"
                    if re.search("慢日志|延迟|slowlog|卡顿|变慢", q)
                    else "redis_memory"
                )
            return result
        key = state.get("replay_id")
        case = cases.get(key) if key else None
        if not case or case.component != component or case.target != expected:
            options = "A、B 或 C" if component == "mysql" else "D"
            result.update(
                strategy=RetrievalStrategy.DIRECT,
                final_answer=f"请为该问题指定匹配的模拟回放 replay_id（{options}）。",
            )
        elif re.search("锁|1213|1205|慢日志|slowlog|wait_edges|卡顿|延迟|变慢", q):
            result.update(
                strategy=RetrievalStrategy.DIRECT,
                final_answer="该回放不含所需观测，请使用匹配的实时探针。",
            )
        return result

    async def retrieve(state: AgentState) -> dict:
        component = state["component"]
        assert component
        query = state.get("guide") or f"{component} {state['user_query']}"
        try:
            diagnosis = state["strategy"] == RetrievalStrategy.AGENT
            kind = "all"
            if diagnosis:
                kind = "sop"
            elif card_topic(query.lower()) or re.search("是什么|什么是|解释|含义|原理", query):
                kind = "card"
            elif re.search("案例|类似故障", query):
                kind = "incident"
            elif re.search("怎么排查|如何排查|排查步骤", query):
                kind = "sop"
            partition = retriever.partitions[component, kind]
            hits = await partition.retrieve(query, top_k=20)
        except RetrievalError:
            hits = []
        if diagnosis:
            guide = state.get("guide") or (
                "mysql_connections" if component == "mysql" else "redis_memory"
            )
            hits = [c for c in hits if c.document_id == guide]
        chunks = await reranker.rerank(query, hits, top_n=3 if diagnosis else 1)
        citations = [
            Citation(
                document_id=c.document_id,
                title=c.title,
                evidence_id=c.metadata["evidence_id"],
                index_version=c.metadata["index_version"],
                reference=c.metadata["reference"],
                revision=c.policy_version,
                chunk_id=c.chunk_id,
                section=c.section,
            )
            for c in chunks
        ]
        result = {"retrieved_chunks": chunks, "citations": citations}
        if not chunks:
            result["final_answer"] = "没有找到匹配的排查手册，已停止诊断。"
        elif state["strategy"] == RetrievalStrategy.SINGLE:
            result["final_answer"] = chunks[0].content
        return result

    async def collect(state: AgentState) -> dict:
        metric = state.get("metric")
        if metric and live and state.get("guide"):
            start = utcnow()
            return {"observations": [await live.read(FIELDS[metric][0])], "sampled_from": start}
        if state.get("guide") and live:
            start, rows = await live.collect(state["guide"])
            return {"observations": rows, "sampled_from": start}
        assert state["component"]
        context = ToolContext(
            user_id=state["user_id"], session_id=state["session_id"], trace_id=state["trace_id"]
        )
        observations = []
        for name in [FIELDS[metric][0]] if metric else TOOLS[state["component"]]:
            try:
                result = await asyncio.wait_for(
                    registry.get(name).run({"replay_id": state["replay_id"]}, context), timeout=2
                )
                values = result.output if result.success else {}
            except (TimeoutError, ToolExecutionError):
                values = {}
            observations.append(
                Observation(tool=name, status="ok" if values else "unavailable", values=values)
            )
        return {"observations": observations}

    def diagnose(state: AgentState) -> dict:
        if state.get("guide"):
            case = Scenario(
                component="mysql" if state["component"] == "mysql" else "redis",
                target=state["target_id"],
                start=state["sampled_from"],
                end=utcnow(),
                samples={},
            )
            key = None
        else:
            key = state["replay_id"]
            case = cases[key]
        if metric := state.get("metric"):
            _, field, title = FIELDS[metric]
            obs = state["observations"][0]
            value = obs.values.get(field) if obs.status == "ok" else None
            if field.endswith("_delta") and (not case.start or case.start >= case.end):
                value = None
            report = Diagnosis(
                source="replay" if key else "live",
                replay_id=key,
                target=case.target,
                start=case.start,
                end=case.end,
                observations=state["observations"],
                finding="insufficient",
                confidence="unknown",
                missing=[],
                next_step="",
            )
            report.finding = "metric" if value is not None else "insufficient"
            report.confidence = "observed" if value is not None else "unknown"
            report.missing = [] if value is not None else [title]
            report.next_step = (
                "核对采样时间和统计口径。" if value is not None else "请补充有效采样。"
            )
            answer = (
                f"{title}为 {value}。" if value is not None else f"缺少有效观测，无法返回{title}。"
            )
        else:
            report, answer = evaluate(key, case, state["observations"], state.get("guide", ""))
        if not key:
            report.run_id = state["run_id"]
        return {"diagnosis": report, "final_answer": answer}

    graph = StateGraph(AgentState)
    graph.add_node("route_dbpilot", route)
    graph.add_node("retrieve_sop", retrieve)
    graph.add_node("collect_observations", collect)
    graph.add_node("evaluate_evidence", diagnose)
    graph.add_edge(START, "route_dbpilot")
    graph.add_conditional_edges(
        "route_dbpilot", lambda s: END if s["final_answer"] else "retrieve_sop"
    )
    graph.add_conditional_edges(
        "retrieve_sop", lambda s: END if s["final_answer"] else "collect_observations"
    )
    graph.add_edge("collect_observations", "evaluate_evidence")
    graph.add_edge("evaluate_evidence", END)
    return graph.compile()
