"""Bounded, read-only replay graph for the first DBPilot milestone."""

import asyncio
import re

from langgraph.graph import END, START, StateGraph

from app.agents.dbpilot.evidence import evaluate
from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.enums import IntentLabel, RetrievalStrategy
from app.core.exceptions import RetrievalError, ToolExecutionError
from app.core.time import utcnow
from app.infra.live import LiveProbes
from app.retrieval.dbpilot import PilotRetriever
from app.retrieval.reranker import DocumentReranker
from app.schemas.agent import IntentResult
from app.schemas.diagnosis import Observation, ReplayId, Scenario
from app.schemas.retrieval import Citation
from app.tools.base import ToolContext
from app.tools.dbpilot import TOOLS
from app.tools.registry import ToolRegistry

WRITE = re.compile(
    r"清空|重启|删除|终止|扩容|修改|清除|杀掉|执行|\b(flushall|flushdb|drop|delete|kill|restart|truncate|shutdown|update|alter)\b",
    re.I,
)


MYSQL_CARD = re.compile(
    r"aborted_(clients|connects)|created_tmp_|临时表|元数据锁|metadata_locks|host_cache|"
    r"max_connect_errors|replica_(io|sql)_running|seconds_behind_source|last_(io|sql)_error|relay log"
)
REDIS_CARD = re.compile(
    r"blocked_clients|blpop|used_memory_rss|allocator_frag_ratio|maxclients|rejected_connections|"
    r"client list|misconf|rdb_last_bgsave_status|master_link_status|master_last_io_seconds_ago|"
    r"(master|slave)_repl_offset|repl_backlog|psync"
)


def card_topic(query: str) -> bool:
    return bool(MYSQL_CARD.search(query) or REDIS_CARD.search(query))


def classify(state: AgentState) -> dict:
    q = state["user_query"].lower()
    mysql = bool(
        MYSQL_CARD.search(q)
        or re.search(
            "mysql|连接池|数据库连接|拿连接|1040|too many connections|1213|1205|锁等待|死锁|data_lock|innodb|threads_connected|threads_running|max_connections|er_con_count_error",
            q,
        )
    )
    redis = bool(
        REDIS_CARD.search(q)
        or re.search(
            "redis|缓存|淘汰|evicted_keys|expired_keys|keyspace_|slowlog|maxmemory|latest_fork|慢日志",
            q,
        )
    )
    component = "mysql" if mysql else "redis"
    label = IntentLabel.FAULT_DIAGNOSIS
    strategy = RetrievalStrategy.AGENT
    answer = None
    if WRITE.search(q):
        label = IntentLabel.OPERATION_REQUEST
        strategy = RetrievalStrategy.REFUSE
        answer = "DBPilot 仅提供只读回放，不能执行系统操作。"
    elif not (mysql or redis):
        label = IntentLabel.OUT_OF_SCOPE
        strategy = RetrievalStrategy.REFUSE
        answer = "当前支持 MySQL 连接问题和 Redis 缓存淘汰分析。"
    elif mysql and redis:
        label = IntentLabel.CLARIFICATION
        strategy = RetrievalStrategy.DIRECT
        answer = "请先选择 MySQL 连接或 Redis 缓存中的一个问题。"
    elif (
        card_topic(q)
        or re.search(
            "案例|类似故障|排查步骤|什么是|是什么|原理|如何区分|怎么区分|如何排查|怎么排查|含义|区别|怎么计算|如何计算|如何判断|为什么会|怎么看|解释",
            q,
        )
        or re.search(
            "1213|1205|锁等待|死锁|data_lock|innodb|slowlog|慢日志|延迟|latest_fork|threads_|keyspace_|maxmemory|expired_keys",
            q,
        )
    ):
        label = IntentLabel.KNOWLEDGE_QA
        strategy = RetrievalStrategy.SINGLE
    elif not re.search(
        "连接|1040|too many connections|er_con_count_error"
        if mysql
        else "缓存|淘汰|命中率|evicted_keys",
        q,
    ):
        label = IntentLabel.OUT_OF_SCOPE
        strategy = RetrievalStrategy.REFUSE
        answer = "这项诊断暂未支持。请询问 MySQL 连接或 Redis 缓存淘汰。"
    return {
        "intent": IntentResult(label=label, confidence=1, prompt_version="rules-v1"),
        "component": component,
        "strategy": strategy,
        "final_answer": answer,
        "refused": strategy == RetrievalStrategy.REFUSE,
    }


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
        if (
            state.get("target_id")
            and not result["refused"]
            and result["strategy"] != RetrievalStrategy.DIRECT
        ):
            component = result["component"]
            query = state["user_query"].lower()
            expected = "orders-lab" if component == "mysql" else "cache-lab"
            if not live or state["target_id"] != expected or state.get("replay_id"):
                result.update(
                    refused=True,
                    strategy=RetrievalStrategy.REFUSE,
                    final_answer="目标不匹配或实时采样未启用。",
                )
            elif re.search(
                r"过去|昨天|昨日|上周|小时前|分钟前|近\s*(半|一|两|几|\d)|最近\s*\d|上个月|历史|上次|早上|上午|下午|昨晚|\d{1,2}[:：]\d{2}|\d{4}-\d{2}",
                query,
            ):
                result.update(
                    strategy=RetrievalStrategy.DIRECT,
                    final_answer="仅支持当前窗口采样，请提供历史监控数据以排查过去的故障。",
                )
                result["intent"].label = IntentLabel.CLARIFICATION
            elif card_topic(query):
                # No live probes support these cards.
                return result
            elif result["strategy"] == RetrievalStrategy.AGENT or not re.search(
                "什么是|是什么|原理|怎么排查|如何排查|案例|区别|含义", query
            ):
                if component == "mysql":
                    guide = (
                        "mysql_locks"
                        if re.search("锁|1205|1213|data_lock", query)
                        else "mysql_connections"
                    )
                else:
                    guide = (
                        "redis_latency"
                        if re.search("慢日志|延迟|slowlog|卡顿", query)
                        else "redis_memory"
                    )
                result.update(strategy=RetrievalStrategy.AGENT, guide=guide)
                result["intent"].label = IntentLabel.FAULT_DIAGNOSIS
            return result
        if result["strategy"] == RetrievalStrategy.AGENT:
            key = state.get("replay_id")
            case = cases.get(key) if key else None
            if not case or case.component != result["component"]:
                result["intent"].label = IntentLabel.CLARIFICATION
                result["strategy"] = RetrievalStrategy.DIRECT
                options = "A、B 或 C" if result["component"] == "mysql" else "D"
                result["final_answer"] = f"请为该问题指定匹配的模拟回放 replay_id（{options}）。"
        return result

    async def retrieve(state: AgentState) -> dict:
        component = state["component"]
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
        if state.get("guide") and live:
            start, rows = await live.collect(state["guide"])
            return {"observations": rows, "sampled_from": start}
        context = ToolContext(
            user_id=state["user_id"], session_id=state["session_id"], trace_id=state["trace_id"]
        )
        observations = []
        for name in TOOLS[state["component"]]:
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
            report, answer = evaluate(None, case, state["observations"], state["guide"])
        else:
            key = state["replay_id"]
            report, answer = evaluate(key, cases[key], state["observations"])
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
