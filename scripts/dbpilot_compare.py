"""Compare both checkpoints using the service provider and identical RRF candidates."""

import asyncio
import json
import math
import time
from statistics import mean, median

from app.config.settings import Settings
from app.providers.reranker import CrossEncoderRerankProvider
from app.retrieval.dbpilot import model_key
from eval.dbpilot_runner import score
from scripts.dbpilot_mine import BASE, ROOT, read_rows


def metrics(row, method):
    labels = {k: v for k, v in row["labels"].items() if v > 0}
    ids = row["rankings"][method]
    return {**score(ids, labels), "recall@20": len(set(ids[:20]) & labels.keys()) / len(labels)}


def summarize(rows):
    report = {}
    for method in rows[0]["rankings"]:
        stats = [metrics(row, method) for row in rows]
        summary = {k: round(mean(s[k] for s in stats), 4) for k in stats[0]}
        if method in ("base", "tuned"):
            ms = sorted(r["ms"][method] for r in rows)
            summary.update(
                p50_ms=round(median(ms), 1), p95_ms=round(ms[math.ceil(len(ms) * 0.95) - 1], 1)
            )
        report[method] = summary
    return report


async def measure(name, path, fit, rows, passages):
    if model_key(str(path)) != fit[name]:
        raise ValueError("Checkpoint changed")
    provider = CrossEncoderRerankProvider(
        Settings(
            _env_file=None,
            cross_encoder_model=str(path),
            cross_encoder_device="cpu",
            cross_encoder_max_length=512,
            cross_encoder_enabled=True,
            cross_encoder_force=True,
        )
    )
    if not provider.available:
        raise RuntimeError(provider.load_error)
    probe = fit["probe"]
    ranking = await provider.rerank(probe[0][0], [p for _, p in probe], top_n=len(probe))
    if name == "tuned":
        scores = fit["scores"]
        diff = max(abs(s - scores[i]) for i, s in ranking)
        expected = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
        if diff > 1e-5 or [i for i, _ in ranking] != expected:
            raise ValueError(f"Export verification failed: {diff}")
        print("reload max error", diff, flush=True)
    for row in rows:
        ids = row["rankings"]["rrf"]
        docs = [passages[key] for key in ids]
        start = time.perf_counter()
        ranked = await provider.rerank(row["query"], docs, top_n=len(ids))
        row.setdefault("ms", {})[name] = (time.perf_counter() - start) * 1000
        row["rankings"][name] = [ids[i] for i, _ in ranked]


async def main():
    import torch

    torch.set_num_threads(5)
    snapshot = json.loads((ROOT / "snapshot.json").read_text(encoding="utf8"))
    fit = json.loads((ROOT / "fit.json").read_text(encoding="utf8"))
    rows = [r for r in read_rows(ROOT / "queries.jsonl") if r["split"] != "train"]
    if any(row["index_version"] != snapshot["version"] for row in rows):
        raise ValueError("Index mismatch")
    for name, path in (("tuned", ROOT / "tuned"), ("base", BASE)):
        print(name, flush=True)
        await measure(name, path, fit, rows, snapshot["passages"])
    report = {}
    for split in ("dev", "test"):
        subset = [r for r in rows if r["split"] == split]
        report[split] = {"all": summarize(subset)}
        for component in ("mysql", "redis"):
            report[split][component] = summarize(
                [r for r in subset if r["case_group_id"].startswith(component)]
            )
        print(split, report[split]["all"])
    (ROOT / "comparison.json").write_text(
        json.dumps(
            dict(index=snapshot["version"], summary=report, rows=rows), ensure_ascii=False, indent=2
        ),
        encoding="utf8",
    )


if __name__ == "__main__":
    asyncio.run(main())
