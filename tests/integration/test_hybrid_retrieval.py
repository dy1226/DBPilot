from pathlib import Path

import pytest

from app.core.exceptions import RetrievalError
from app.providers.embeddings import HashEmbeddingProvider
from app.retrieval.dbpilot import PilotRetriever
from app.retrieval.dbpilot_index import Index


async def test_hybrid_preserves_scope_when_dense_unavailable(tmp_path, monkeypatch):
    index = Index(tmp_path, "test", HashEmbeddingProvider(64))
    snap, _ = await index.build(Path("corpus/dbpilot"))
    search = PilotRetriever(snap, index.embedder, 60).partitions["mysql", "card"]

    def fail(*args, **kwargs):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(index.embedder, "embed", fail)
    hits = await search.retrieve("Seconds_Behind_Source", top_k=3)
    assert hits[0].document_id == "mysql_lag"
    assert all(h.metadata["component"] == "mysql" for h in hits)
    monkeypatch.setattr(search._bm25, "search", fail)
    with pytest.raises(RetrievalError):
        await search.retrieve("Seconds_Behind_Source", top_k=3)
