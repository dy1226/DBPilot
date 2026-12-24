"""Reproducible retrieval ablation with evidence-level relevance labels."""

import asyncio
import json
import math
import statistics
import time
from pathlib import Path

from app.config.settings import Settings
from app.retrieval.dbpilot import build_pilot, model_key
from app.retrieval.dbpilot_index import digest
from app.retrieval.fusion import reciprocal_rank_fusion

GOLD = Path("datasets/dbpilot/gold/retrieval.jsonl")


def score(ids: list[str], labels: dict[str, int]) -> dict[str, float]:
    ranked = list(dict.fromkeys(ids))

    def dcg(grades: list[int]) -> float:
        return sum((2**grade - 1) / math.log2(i + 2) for i, grade in enumerate(grades[:5]))

    ideal = dcg(sorted(labels.values(), reverse=True))
    return {
        "recall@5": len(set(ranked[:5]) & labels.keys()) / len(labels),
        "mrr@5": next((1 / i for i, key in enumerate(ranked[:5], 1) if labels.get(key) == 2), 0.0),
        "ndcg@5": dcg([labels.get(key, 0) for key in ranked]) / ideal,
    }


async def evaluate(settings: Settings) -> dict:
    search, ranker, _ = await build_pilot(settings)
    gold = GOLD.read_text(encoding="utf8")
    questions = [json.loads(line) for line in gold.splitlines() if line.strip()]
    available = {r.chunk.metadata["evidence_id"] for r in search.records}
    if not questions:
        raise ValueError("No evaluation questions")
    if len(set(q["id"] for q in questions)) != len(questions):
        raise ValueError("Duplicate question")
    for row in questions:
        if not row["labels"].keys() <= available or 2 not in row["labels"].values():
            raise ValueError(f"Invalid evidence labels for {row['id']}")
    results = []
    for row in questions:
        query = row["query"]
        start = time.perf_counter()
        bm = search.lexical.search(query, top_k=20)
        dense = await search.dense.search(query, top_k=20)
        fused = reciprocal_rank_fusion([bm, dense], k=settings.rrf_k)[:20]
        ranked = await ranker.rerank(query, fused, top_n=5)
        rankings = {
            name: [c.metadata["evidence_id"] for c in chunks]
            for name, chunks in {
                "bm25": bm,
                "vector": dense,
                "rrf": fused,
                "rerank": ranked,
            }.items()
        }
        results.append(
            {
                **row,
                "rankings": rankings,
                "pipeline_ms": round((time.perf_counter() - start) * 1000, 2),
                "scores": {name: score(ids, row["labels"]) for name, ids in rankings.items()},
            }
        )
    summary = {
        name: {
            metric: round(statistics.mean(row["scores"][name][metric] for row in results), 4)
            for metric in scores
        }
        for name, scores in results[0]["scores"].items()
    }
    timings = sorted(r["pipeline_ms"] for r in results)
    if search.external is not None:
        search.external.close()
    return {
        "pipeline_p95_ms": timings[math.ceil(len(timings) * 0.95) - 1],
        "candidate_recall@20": round(
            statistics.mean(
                len(set(r["rankings"]["rrf"]) & r["labels"].keys()) / len(r["labels"])
                for r in results
            ),
            4,
        ),
        "backend": settings.dbpilot_backend,
        "embedding": search.model,
        "reranker": model_key(settings.cross_encoder_model)
        if settings.dbpilot_backend == "bge"
        else "lexical",
        "index_version": search.version,
        "gold_version": digest(gold),
        "n": len(results),
        "rrf_k": settings.rrf_k,
        "summary": summary,
        "details": results,
    }


async def main() -> None:
    settings = Settings()
    result = await evaluate(settings)
    path = Path("eval/reports") / f"dbpilot-{settings.dbpilot_backend}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps({k: v for k, v in result.items() if k != "details"}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
