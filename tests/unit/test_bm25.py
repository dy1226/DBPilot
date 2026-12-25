from pathlib import Path

from app.retrieval.bm25 import BM25Retriever
from app.retrieval.dbpilot_index import read_corpus


def test_stable_chunk_ids_and_identifier_match():
    root = Path("corpus/dbpilot")
    chunks = read_corpus(root)
    assert [c.chunk_id for c in chunks] == [c.chunk_id for c in read_corpus(root)]
    hits = BM25Retriever(chunks).search("Seconds_Behind_Source", top_k=1)
    assert hits[0].document_id == "mysql_lag"
