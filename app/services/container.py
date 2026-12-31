"""Compose a single read-only DBPilot runtime."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config.settings import Settings
from app.infra.rate_limit import InMemoryRateLimiter
from app.repositories.db import create_engine, create_session_factory, init_schema
from app.retrieval.dbpilot import PilotRetriever, build_pilot
from app.retrieval.reranker import DocumentReranker
from app.retrieval.vector import InMemoryVectorStore, QdrantVectorStore
from app.services.chat_service import ChatService
from app.tools.dbpilot import load_replays, replay_registry


@dataclass
class AppContainer:
    settings: Settings
    chat_service: ChatService
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    retriever: PilotRetriever
    vector_store: InMemoryVectorStore | QdrantVectorStore
    reranker: DocumentReranker

    async def aclose(self) -> None:
        try:
            await self.chat_service.assistant.aclose()
            if closer := getattr(self.vector_store, "close", None):
                closer()
        finally:
            await self.engine.dispose()


async def build_container(settings: Settings) -> AppContainer:
    engine = create_engine(settings)
    try:
        await init_schema(engine)
        factory = create_session_factory(engine)
        cases = load_replays()
        retriever, reranker, store = await build_pilot(settings)
        chat = ChatService(
            settings=settings,
            retriever=retriever,
            reranker=reranker,
            session_factory=factory,
            rate_limiter=InMemoryRateLimiter(limit=settings.rate_limit_per_minute),
            registry=replay_registry(cases),
            replays=cases,
        )
        return AppContainer(settings, chat, engine, factory, retriever, store, reranker)
    except BaseException:
        await engine.dispose()
        raise
