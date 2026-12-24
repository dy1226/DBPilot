"""Build isolated lexical and dense search spaces from the same immutable snapshot."""

import hashlib
from pathlib import Path

from app.config.settings import Settings
from app.providers.base import EmbeddingProvider
from app.providers.embeddings import BgeM3EmbeddingProvider, HashEmbeddingProvider
from app.providers.reranker import CrossEncoderRerankProvider, LexicalRerankProvider
from app.retrieval.bm25 import BM25Retriever
from app.retrieval.dbpilot_index import Index, Snapshot
from app.retrieval.hybrid import HybridRetriever
from app.retrieval.reranker import DocumentReranker
from app.retrieval.vector import (
    InMemoryVectorStore,
    QdrantVectorStore,
    VectorRecord,
    VectorRetriever,
)


def model_key(model: str) -> str:
    """Local checkpoint changes must invalidate the embedding namespace."""
    root = Path(model)
    if not root.is_dir():
        return model
    checksum = hashlib.sha256()
    for item in sorted(root.rglob("*")):
        if item.is_file() and item.suffix in {".safetensors", ".bin", ".json", ".model", ".txt"}:
            checksum.update(item.relative_to(root).as_posix().encode())
            with item.open("rb") as stream:
                checksum.update(hashlib.file_digest(stream, "sha256").digest())
    return root.name + "@" + checksum.hexdigest()[:16]


def make_index(settings: Settings) -> Index:
    root = Path(settings.dbpilot_index_dir)
    if settings.dbpilot_backend == "offline":
        return Index(root, "hash-v1-512", HashEmbeddingProvider(dim=512))
    embedding = BgeM3EmbeddingProvider(settings)
    if not embedding.available:
        raise RuntimeError(f"BGE embedding required: {embedding.load_error}")
    return Index(root, f"{model_key(settings.local_embedding_model)}:{embedding.dim}", embedding)


def make_reranker(settings: Settings) -> DocumentReranker:
    if settings.dbpilot_backend == "offline":
        return DocumentReranker(LexicalRerankProvider())
    provider = CrossEncoderRerankProvider(settings)
    if not provider.available:
        raise RuntimeError(f"BGE reranker required: {provider.load_error}")
    return DocumentReranker(provider)


class PilotRetriever(HybridRetriever):
    """Each partition filters public documents before either channel applies top-k."""

    def __init__(self, snap: Snapshot, embedder: EmbeddingProvider, k: int, qdrant_url: str = ""):
        self.version = snap.version
        self.model = snap.model
        self.embedder = embedder
        self.records = []
        for chunk, v in zip(snap.chunks, snap.vectors, strict=True):
            c = chunk.model_copy(deep=True)
            c.metadata["index_version"] = self.version
            self.records.append(VectorRecord(c, v))
        self.external = None
        if qdrant_url:
            self.external = QdrantVectorStore(
                qdrant_url,
                "dbpilot_" + self.version,
                snap.dim,
                filters={"scope": "public", "index_version": self.version},
            )
            self.external.upsert(self.records)
        self.lexical, self.dense = self._channels(self.records)
        super().__init__(self.lexical, self.dense, rrf_k=k)
        self.partitions: dict[tuple[str, str], HybridRetriever] = {}
        for component in ("mysql", "redis"):
            for kind in ("all", "sop", "card", "incident"):
                records = [
                    r
                    for r in self.records
                    if r.chunk.metadata["component"] == component
                    and (kind == "all" or r.chunk.metadata["kind"] == kind)
                ]
                filters = {"component": component}
                if kind != "all":
                    filters["kind"] = kind
                self.partitions[component, kind] = HybridRetriever(
                    *self._channels(records, **filters), rrf_k=k
                )

    def _channels(
        self, records: list[VectorRecord], **filters: str
    ) -> tuple[BM25Retriever, VectorRetriever]:
        store: InMemoryVectorStore | QdrantVectorStore
        if self.external:
            store = self.external.scoped(**filters)
        else:
            store = InMemoryVectorStore()
            store.upsert(records)
        return BM25Retriever([r.chunk for r in records]), VectorRetriever(store, self.embedder)


async def build_pilot(
    settings: Settings,
) -> tuple[PilotRetriever, DocumentReranker, InMemoryVectorStore | QdrantVectorStore]:
    index = make_index(settings)
    ranker = make_reranker(settings)
    if index.pointer.exists():
        snap = index.read()
    else:
        snap, _ = await index.build(Path(settings.dbpilot_corpus_dir))
    search = PilotRetriever(snap, index.embedder, settings.rrf_k, settings.dbpilot_qdrant_url)
    store = search.dense.store
    return search, ranker, store
