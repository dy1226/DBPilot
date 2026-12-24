import json
import shutil
from pathlib import Path

import pytest

from app.config.settings import Settings
from app.providers.embeddings import HashEmbeddingProvider
from app.retrieval.dbpilot import PilotRetriever, make_index, make_reranker
from app.retrieval.dbpilot_index import Index, read_corpus
from app.retrieval.tokenizer import tokenize
from eval.dbpilot_runner import GOLD, score

ROOT = Path("corpus/dbpilot")


@pytest.fixture
def corpus(tmp_path):
    return shutil.copytree(ROOT, tmp_path / "source")


def test_gold_is_separate_and_resolvable():
    chunks = read_corpus(ROOT)
    assert len({c.document_id for c in chunks}) == 40
    assert len(chunks) == 48
    valid = {c.metadata["evidence_id"] for c in chunks}
    questions = [json.loads(row) for row in GOLD.read_text(encoding="utf8").splitlines()]
    assert len(set(q["query"] for q in questions)) == 40
    for q in questions:
        assert q["labels"].keys() <= valid
        assert sorted(q["labels"].values()) == [1, 2]
        assert all(q["query"] not in c.content for c in chunks)


@pytest.mark.parametrize(
    "text",
    [
        "ER_CON_COUNT_ERROR",
        "Connection_errors_max_connections",
        "1040",
        "maxmemory-policy",
        "data_lock_waits",
    ],
)
def test_identifier(text):
    assert text.lower() in tokenize(f"排查{text}时")


async def test_updates_delete_rollback_and_pinned_reader(corpus, tmp_path):
    index = Index(tmp_path / "idx", "fixture", HashEmbeddingProvider(64))
    old, count = await index.build(corpus)
    assert count == 48
    original = PilotRetriever(old, index.embedder, 60)
    same, count = await index.build(corpus)
    assert count == 0 and same.version == old.version
    card = corpus / "card/mysql_pool.md"
    card.write_text(card.read_text(encoding="utf8") + "\n补充观测", encoding="utf8")
    changed, count = await index.build(corpus)
    assert count == 1 and changed.version != old.version
    a, b = [next(c for c in s.chunks if c.document_id == "mysql_pool") for s in (old, changed)]
    assert a.metadata["evidence_id"] == b.metadata["evidence_id"] and a.chunk_id != b.chunk_id
    manifest = corpus / "manifest.jsonl"
    lines = manifest.read_text(encoding="utf8").splitlines()
    manifest.write_text(
        "\n".join(row for row in lines if json.loads(row)["id"] != "mysql_pool"), encoding="utf8"
    )
    latest, count = await index.build(corpus)
    assert count == 0
    new = PilotRetriever(index.read(), index.embedder, 60)
    assert new.version == latest.version
    for search, expected in [(original, True), (new, False)]:
        for hits in (
            search.lexical.search("连接池", top_k=len(old.chunks)),
            await search.dense.search("连接池", top_k=len(old.chunks)),
        ):
            assert any(c.document_id == "mysql_pool" for c in hits) == expected
    index.activate(old.version)
    assert index.read().version == old.version


async def test_failed_publication_keeps_prior_version(corpus, tmp_path, monkeypatch):
    index = Index(tmp_path / "idx", "fixture", HashEmbeddingProvider(32))
    snap, _ = await index.build(corpus)

    async def broken(texts):
        return [[0] for _ in texts]

    monkeypatch.setattr(index.embedder, "embed", broken)
    with (corpus / "card/mysql_limit.md").open("a", encoding="utf8") as f:
        f.write("new line")
    with pytest.raises(ValueError, match="embedding"):
        await index.build(corpus)
    assert index.read().version == snap.version
    with pytest.raises(ValueError):
        index.activate("../../gold")
    assert index.read().version == snap.version


@pytest.mark.parametrize(
    "change", [{"path": "../../gold/answers.md"}, {"scope": "private"}, {"usage": "training"}]
)
def test_invalid_manifest(corpus, change):
    path = corpus / "manifest.jsonl"
    row = json.loads(path.read_text(encoding="utf8").splitlines()[0])
    path.write_text(json.dumps({**row, **change}), encoding="utf8")
    with pytest.raises(ValueError):
        read_corpus(corpus)


async def test_scope_precedes_ranking(tmp_path):
    index = Index(tmp_path, "fixture", HashEmbeddingProvider())
    snap, _ = await index.build(ROOT)
    search = PilotRetriever(snap, index.embedder, 60)
    for component, kind in search.partitions:
        hits = await search.partitions[component, kind].retrieve("Redis MySQL", top_k=50)
        assert hits and all(c.metadata["component"] == component for c in hits)
        assert all(c.metadata["index_version"] == snap.version for c in hits)
        if kind != "all":
            assert all(c.metadata["kind"] == kind for c in hits)


async def test_qdrant_roundtrip_and_filters(tmp_path):
    index = Index(tmp_path, "fixture", HashEmbeddingProvider(32))
    snap, _ = await index.build(ROOT)
    search = PilotRetriever(snap, index.embedder, 60, ":memory:")
    try:
        rows = await search.partitions["redis", "incident"].retrieve("MySQL 1213", top_k=32)
        assert len(rows) == 4
        dense = await search.dense.search("Redis", top_k=48)
        assert len(dense) == 48
        for hit in dense:
            assert hit.metadata["evidence_id"] and hit.metadata["index_version"] == snap.version
        assert all(
            row.metadata["component"] == "redis" and row.metadata["kind"] == "incident"
            for row in rows
        )
    finally:
        search.external.close()


def test_strict_models_cannot_fallback():
    settings = Settings(
        dbpilot_backend="bge", local_embedding_enabled=False, cross_encoder_enabled=False
    )
    with pytest.raises(RuntimeError, match="embedding required"):
        make_index(settings)
    with pytest.raises(RuntimeError, match="reranker required"):
        make_reranker(settings)


def test_embedding_namespace_follows_weights(tmp_path):
    from app.retrieval.dbpilot import model_key

    path = tmp_path / "model.safetensors"
    path.write_bytes(b"v1")
    before = model_key(str(tmp_path))
    path.write_bytes(b"v2")
    assert before != model_key(str(tmp_path))


def test_metrics():
    scores = score(["a", "a", "b"], {"a": 1, "b": 2})
    assert scores["recall@5"] == 1 and scores["mrr@5"] == 0.5
    assert 0 < scores["ndcg@5"] < 1
    assert score(["b", "a"], {"a": 1, "b": 2})["ndcg@5"] == 1
