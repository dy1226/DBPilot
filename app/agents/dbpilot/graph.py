"""Bounded, read-only replay graph for the first DBPilot milestone."""

import asyncio
import re

from langgraph.graph import END, START, StateGraph

from app.agents.dbpilot.evidence import evaluate
from app.agents.state import AgentState
from app.core.enums import IntentLabel, RetrievalStrategy
from app.core.exceptions import RetrievalError, ToolExecutionError
from app.retrieval.hybrid import HybridRetriever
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


def classify(state: AgentState) -> dict:
    q = state["user_query"].lower()
    mysql = bool(re.search("mysql|连接池|数据库连接|拿连接|1040|too many connections", q))
    redis = bool(re.search("redis|缓存|淘汰|evicted_keys", q))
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
    elif not re.search(
        "连接|1040|too many connections" if mysql else "缓存|淘汰|命中率|evicted_keys", q
    ):
        label = IntentLabel.OUT_OF_SCOPE
        strategy = RetrievalStrategy.REFUSE
        answer = "这项诊断暂未支持。请询问 MySQL 连接或 Redis 缓存淘汰。"
    elif re.search("什么是|是什么|原理|如何区分|怎么区分|如何排查|怎么排查", q):
        label = IntentLabel.KNOWLEDGE_QA
        strategy = RetrievalStrategy.SINGLE
    return {
        "intent": IntentResult(label=label, confidence=1, prompt_version="rules-v1"),
        "component": component,
        "strategy": strategy,
        "final_answer": answer,
        "refused": strategy == RetrievalStrategy.REFUSE,
    }


def build_dbpilot_graph(
    retriever: HybridRetriever,
    reranker: DocumentReranker,
    registry: ToolRegistry,
    cases: dict[ReplayId, Scenario],
):
    def route(state: AgentState) -> dict:
        result = classify(state)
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
        query = f"{component} {state['user_query']}"
        try:
            hits = await retriever.retrieve(query, top_k=8)
        except RetrievalError:
            hits = []
        scoped = [c for c in hits if c.document_id.startswith(component + "_")]
        chunks = await reranker.rerank(query, scoped, top_n=1)
        citations = [
            Citation(
                document_id=c.document_id,
                title=c.section or c.title,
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
