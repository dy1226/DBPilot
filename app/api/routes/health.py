"""Liveness and readiness probes."""

from fastapi import APIRouter, Depends

from app.api.dependencies import get_container
from app.schemas.health import (
    CapabilitiesResponse,
    DependencyStatus,
    LivenessResponse,
    ReadinessResponse,
)
from app.services.container import AppContainer

router = APIRouter(tags=["health"])


@router.get("/health", response_model=LivenessResponse)
async def liveness() -> LivenessResponse:
    return LivenessResponse()


@router.get("/ready", response_model=ReadinessResponse)
async def readiness(
    container: AppContainer = Depends(get_container),
) -> ReadinessResponse:
    """Check the database and active vector store."""
    deps: list[DependencyStatus] = []
    try:
        from sqlalchemy import text

        async with container.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        deps.append(DependencyStatus(name="database", ready=True))
    except Exception as exc:
        deps.append(DependencyStatus(name="database", ready=False, detail=type(exc).__name__))

    store = container.vector_store
    if store is not None:
        try:
            vector_ok = bool(store.ping())
            deps.append(
                DependencyStatus(
                    name="vector_store",
                    ready=vector_ok,
                    detail=type(store).__name__,
                )
            )
        except Exception as exc:
            deps.append(
                DependencyStatus(name="vector_store", ready=False, detail=type(exc).__name__)
            )

    ready = all(item.ready for item in deps)
    return ReadinessResponse(ready=ready, dependencies=deps)


@router.get("/capabilities", response_model=CapabilitiesResponse)
async def capabilities(
    container: AppContainer = Depends(get_container),
) -> CapabilitiesResponse:
    """Report the concrete backends selected after startup and fallbacks."""
    reranker_provider = container.reranker
    provider = getattr(reranker_provider, "_provider", None)
    reranker = getattr(provider, "backend", "unknown")
    vector_store_type = type(container.vector_store).__name__
    vector_store = "memory" if vector_store_type == "InMemoryVectorStore" else vector_store_type
    retriever = "bm25+" + container.retriever.model
    return CapabilitiesResponse(
        index_version=getattr(container.retriever, "version", None),
        database="sqlite" if container.settings.use_sqlite else "postgresql",
        cache="none",
        vector_store=vector_store,
        retriever=retriever,
        reranker=reranker,
        llm="offline",
        degraded=False,
    )
