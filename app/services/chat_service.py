"""Chat orchestration: graph execution, streaming and persistence."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.dbpilot.assistant import Assistant
from app.agents.dbpilot.graph import build_dbpilot_graph
from app.agents.dbpilot.memory import load, remember
from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.exceptions import AppError, GuardrailError, RateLimitError
from app.core.ids import new_id
from app.core.request_scope import request_session
from app.infra.rate_limit import RateLimiter
from app.observability.metrics import REQUEST_LATENCY, REQUESTS, ROUTING
from app.repositories.models import DiagnosisRun, ObservationRow
from app.repositories.session_repository import SessionRepository
from app.retrieval.dbpilot import PilotRetriever
from app.retrieval.reranker import DocumentReranker
from app.schemas.chat import ChatRequest, ChatResponse
from app.schemas.common import LatencyBreakdown, ModelTrace, TokenUsage
from app.schemas.diagnosis import ReplayId, Scenario
from app.schemas.memory import MemoryInfo
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


class ChatService:
    def __init__(
        self,
        *,
        settings: Settings,
        retriever: PilotRetriever,
        reranker: DocumentReranker,
        session_factory: async_sessionmaker[AsyncSession],
        rate_limiter: RateLimiter,
        registry: ToolRegistry,
        replays: dict[ReplayId, Scenario],
    ) -> None:
        self.settings = settings
        self._session_factory = session_factory
        self._rate_limiter = rate_limiter
        self.registry = registry
        self.assistant = Assistant(settings)
        self._graph = build_dbpilot_graph(
            retriever, reranker, registry, replays, settings, self.assistant
        )

    async def chat(self, request: ChatRequest, *, trace_id: str) -> ChatResponse:
        await self._enforce_rate_limit(request.user_id)
        started = time.perf_counter()
        session_id = request.session_id or new_id("sess_")
        async with request_session(self._session_factory) as db:
            state = await self._initial_state(db, request, session_id, trace_id)
            result = await self._invoke(state)
            response = self._to_response(result, session_id=session_id, trace_id=trace_id)
            await self._persist(db, request, response, state=result)
            await db.commit()
        self._observe(response, started)
        return response

    async def stream(self, request: ChatRequest, *, trace_id: str) -> AsyncIterator[dict]:
        """SSE: report progress, then send only the validated user-facing answer."""
        await self._enforce_rate_limit(request.user_id)
        started = time.perf_counter()
        session_id = request.session_id or new_id("sess_")
        async with request_session(self._session_factory) as db:
            state = await self._initial_state(db, request, session_id, trace_id)
            yield {
                "event": "started",
                "session_id": session_id,
                "trace_id": trace_id,
                **({"run_id": state["run_id"]} if state.get("run_id") else {}),
            }
            queue: asyncio.Queue[dict | None] = asyncio.Queue()
            holder: dict = {"merged": dict(state), "guardrail": None, "error": None}

            async def _run_graph() -> None:
                try:
                    async for mode, update in self._graph.astream(
                        state, stream_mode=["updates", "custom"]
                    ):
                        if mode == "custom":
                            holder["streamed"] = True
                            await queue.put(update)
                            continue
                        for node, payload in update.items():
                            if isinstance(payload, dict):
                                holder["merged"].update(payload)
                            event: dict = {"event": "node", "node": node}
                            if isinstance(payload, dict) and payload.get("intent"):
                                event["intent"] = payload["intent"].label.value
                            if isinstance(payload, dict) and payload.get("strategy"):
                                event["strategy"] = payload["strategy"].value
                            if isinstance(payload, dict) and payload.get("agent"):
                                agent = payload["agent"]
                                if node == "plan_check" and not agent.stop:
                                    event.update(
                                        guide=payload["guide"],
                                        selected_by=payload["selected_by"],
                                        round=len(agent.steps) + 1,
                                    )
                                elif node == "run_check" and not agent.stop:
                                    event["check"] = agent.steps[-1].model_dump(mode="json")
                            if node == "resolve_context":
                                event["memory"] = payload["memory"].model_dump(mode="json")
                            await queue.put(event)
                except GuardrailError as exc:
                    holder["guardrail"] = exc
                except Exception as exc:  # graph failures surface after the queue drains
                    holder["error"] = exc
                finally:
                    await queue.put(None)

            task = asyncio.create_task(_run_graph())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield item
                await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

            if holder["guardrail"] is not None:
                exc = holder["guardrail"]
                await db.commit()
                yield {
                    "event": "answer",
                    "data": ChatResponse(
                        answer=exc.message,
                        session_id=session_id,
                        trace_id=trace_id,
                        refused=True,
                        error_code=exc.error_code.value,
                    ).model_dump(mode="json"),
                }
                yield {"event": "done", "trace_id": trace_id}
                return
            if holder["error"] is not None:
                raise holder["error"]
            merged: AgentState = holder["merged"]
            response = self._to_response(merged, session_id=session_id, trace_id=trace_id)
            await self._persist(db, request, response, state=merged)
            await db.commit()
        self._observe(response, started)
        # Never stream the LLM's JSON envelope or an answer that may still be
        # replaced by the faithfulness check. Only the final answer is public.
        if not holder.get("streamed"):
            for index in range(0, len(response.answer), 48):
                yield {"event": "token", "text": response.answer[index : index + 48]}
        yield {"event": "answer", "data": response.model_dump(mode="json")}
        yield {"event": "done", "trace_id": trace_id}

    async def _enforce_rate_limit(self, user_id: str) -> None:
        allowed = await self._rate_limiter.allow(f"user:{user_id}")
        if not allowed:
            raise RateLimitError()

    async def _initial_state(
        self,
        db: AsyncSession,
        request: ChatRequest,
        session_id: str,
        trace_id: str,
    ) -> AgentState:
        sessions = SessionRepository(db)
        row = await sessions.get_or_create(session_id, request.user_id)
        previous = row.summary
        ctx = load(previous, self.settings)
        await db.commit()
        return {
            "trace_id": trace_id,
            "session_id": session_id,
            "user_id": request.user_id,
            "user_query": request.message,
            **(
                {"target_id": request.target_id, "run_id": new_id("run_")}
                if request.target_id
                else {}
            ),
            **({"replay_id": request.replay_id} if request.replay_id else {}),
            "summary": previous,
            "context": ctx,
            "memory": MemoryInfo(turn=ctx.turn + 1),
            "retrieved_chunks": [],
            "tool_results": [],
            "citations": [],
            "refused": False,
            "step_count": 0,
            "llm": ModelTrace(),
            "token_usage": TokenUsage(),
            "latency": LatencyBreakdown(),
        }

    async def _invoke(self, state: AgentState) -> AgentState:
        try:
            # LangGraph widens the state to dict[str, Any]; the graph contract is AgentState.
            return cast(AgentState, await self._graph.ainvoke(state))
        except GuardrailError as exc:
            return {
                **state,
                "final_answer": exc.message,
                "refused": True,
                "error": exc.error_code.value,
            }
        except AppError:
            raise

    async def _persist(
        self,
        db: AsyncSession,
        request: ChatRequest,
        response: ChatResponse,
        *,
        state: AgentState,
    ) -> None:
        sessions = SessionRepository(db)
        report = response.diagnosis
        if report and report.source == "live" and report.run_id:
            db.add(
                DiagnosisRun(
                    run_id=report.run_id,
                    target_id=report.target,
                    owner_id=request.user_id,
                    status="partial" if report.missing else "completed",
                    report=report.model_dump_json(exclude={"observations"}),
                    citations=json.dumps(
                        [c.model_dump() for c in response.citations], ensure_ascii=False
                    ),
                )
            )
            await db.flush()
            for obs in report.observations:
                db.add(
                    ObservationRow(
                        run_id=report.run_id, tool=obs.tool, payload=obs.model_dump_json()
                    )
                )
        await sessions.append_message(
            response.session_id, "user", "[实时采样]" if request.target_id else request.message
        )
        await sessions.append_message(response.session_id, "assistant", response.answer)
        if self.settings.dbpilot_memory:
            response.memory.saved = await sessions.save_summary(
                response.session_id, remember(state, self.settings), previous=state["summary"]
            )
        else:
            response.memory.saved = False

    def _to_response(
        self,
        result: AgentState,
        *,
        session_id: str,
        trace_id: str,
    ) -> ChatResponse:
        answer = result.get("final_answer") or "暂时无法回答，请稍后重试。"
        strategy = result.get("strategy")
        intent = result.get("intent")
        return ChatResponse(
            answer=answer,
            diagnosis=result.get("diagnosis"),
            session_id=session_id,
            trace_id=trace_id,
            intent=intent.label if intent else None,
            complexity=result.get("query_complexity"),
            strategy=strategy,
            citations=result.get("citations") or [],
            refused=bool(result.get("refused")),
            error_code=result.get("error"),
            memory=result["memory"],
            llm=result.get("llm") or ModelTrace(),
            token_usage=result.get("token_usage") or TokenUsage(),
            latency=result.get("latency") or LatencyBreakdown(),
        )

    def _observe(self, response: ChatResponse, started: float) -> None:
        total_ms = (time.perf_counter() - started) * 1000
        response.latency.total_ms = total_ms
        REQUESTS.labels(
            strategy=(response.strategy.value if response.strategy else "unknown"),
            intent=(response.intent.value if response.intent else "unknown"),
            status="ok" if not response.refused else "refused",
        ).inc()
        if response.strategy:
            ROUTING.labels(strategy=response.strategy.value).inc()
        REQUEST_LATENCY.observe(total_ms / 1000)
        logger.info(
            "chat_completed",
            extra={
                "trace_id": response.trace_id,
                "strategy": response.strategy.value if response.strategy else None,
                "intent": response.intent.value if response.intent else None,
                "latency_ms": round(total_ms, 1),
            },
        )
