"""Read-only evidence lookup for the public DBPilot corpus."""

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.api.dependencies import get_container
from app.retrieval.dbpilot import PilotRetriever
from app.schemas.retrieval import RetrievedChunk
from app.services.container import AppContainer

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


class Lookup(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500)
    component: Literal["mysql", "redis"]
    kind: Literal["all", "card", "incident", "sop"] = "all"
    rerank: bool = True
    top_k: int = Field(default=5, ge=1, le=10)


class Matches(BaseModel):
    index_version: str
    results: list[RetrievedChunk]


@router.post("/search")
async def lookup(payload: Lookup, container: AppContainer = Depends(get_container)) -> Matches:
    search = container.retriever
    assert isinstance(search, PilotRetriever) and container.reranker is not None
    partition = search.partitions[payload.component, payload.kind]
    candidates = await partition.retrieve(payload.query, top_k=20)
    results = (
        await container.reranker.rerank(payload.query, candidates, top_n=payload.top_k)
        if payload.rerank
        else candidates[: payload.top_k]
    )
    return Matches(index_version=search.version, results=results)
