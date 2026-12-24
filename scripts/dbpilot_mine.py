"""Create a frozen retrieval pool and mine only explicitly graded negatives."""

import argparse
import asyncio
import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from app.config.settings import Settings
from app.retrieval.dbpilot import PilotRetriever, make_index
from app.retrieval.fusion import reciprocal_rank_fusion
from eval.dbpilot_runner import GOLD

ROOT = Path("data/local/m4")
SOURCE = Path("datasets/dbpilot/rerank/groups.jsonl")
BASE = Path("data/local/models/bge-reranker-base")
PREFIXES = (
    "",
    "请教一下，",
    "值班遇到这个问题，",
    "线上排查时发现，",
    "麻烦帮我分析一下，",
    "监控巡检时有个疑问，",
)


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


def normalize(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text).casefold())


def expand(groups, evidence, reserved, allow_synthetic=False):
    owners = {}
    seen = {normalize(q) for q in reserved}
    seeds = {}
    rows = []
    for group in groups:
        gid, split = group["case_group_id"], group["split"]
        if split not in ("train", "dev", "test") or gid in owners or not group["questions"]:
            raise ValueError(f"Invalid group: {gid}")
        approved = group["review"] == "approved" and group.get("reviewer")
        if not approved and not (
            allow_synthetic and group["source"] == "synthetic-v1" and group["review"] == "draft"
        ):
            raise ValueError(f"Review required: {gid}")
        owners[gid] = split
    for group in groups:
        gid, split = group["case_group_id"], group["split"]
        pos, neg = group["positive"], group["negatives"]
        partial = group.get("partial", [])
        ids = [pos, *partial, *neg]
        if pos.split("#")[0] != gid or len(set(ids)) != len(ids) or not set(ids) <= evidence:
            raise ValueError(f"Invalid labels: {gid}")
        if any(owners.get(key.split("#")[0]) != split for key in ids):
            raise ValueError(f"Cross-split evidence: {gid}")
        if split == "train" and len(neg) < 2:
            raise ValueError(f"Missing negatives: {gid}")
        grades = {pos: 2, **dict.fromkeys(partial, 1), **dict.fromkeys(neg, 0)}
        for i, seed in enumerate(group["questions"]):
            clean = normalize(seed)
            if (
                clean in seen
                or clean in seeds
                or any(
                    split != other and SequenceMatcher(None, clean, prev).ratio() >= 0.85
                    for prev, other in seeds.items()
                )
            ):
                raise ValueError(f"Duplicate seed: {gid}")
            seeds[clean] = split
            if re.search(r"@|://|password\s*=|(?:\d+\.){3}\d+", seed, re.I):
                raise ValueError(f"Sensitive query: {gid}")
            for j, prefix in enumerate(PREFIXES if split == "train" else ("",)):
                query = gid.split("_")[0].upper() + " " + prefix + seed
                key = normalize(query)
                if not normalize(seed) or key in seen or normalize(seed) in reserved:
                    raise ValueError(f"Duplicate or empty query: {gid}")
                seen.add(key)
                rows.append(
                    dict(
                        qid=f"{gid}-{i}-{j}",
                        case_group_id=gid,
                        split=split,
                        query=query,
                        labels=grades,
                        review=group["review"],
                        source=group["source"],
                    )
                )
    return rows


def mine(row, passages):
    labels = row["labels"]
    ranked = row["rankings"]["pool"]
    negatives = [key for key in ranked if labels.get(key) == 0][:2]
    if row["split"] != "train" or len(negatives) != 2:
        raise ValueError("Expected two training negatives")
    positive = next(key for key, value in labels.items() if value == 2)
    return [
        dict(
            qid=row["qid"],
            query=row["query"],
            evidence_id=key,
            passage=passages[key],
            label=float(labels[key] == 2),
        )
        for key in [positive, *negatives]
    ]


async def prepare(allow_synthetic):
    settings = Settings(
        _env_file=None,
        dbpilot_backend="bge",
        local_embedding_model="data/local/models/bge-small-zh-v1.5",
        local_embedding_enabled=True,
        local_embedding_device="cpu",
        dbpilot_index_dir=str(ROOT / "index"),
        rrf_k=60,
    )
    index = make_index(settings)
    snap, _ = await index.build(Path("corpus/dbpilot"))
    search = PilotRetriever(snap, index.embedder, 60)
    passages = {c.metadata["evidence_id"]: c.content for c in snap.chunks}
    if len(passages) != len(snap.chunks):
        raise ValueError("Expected one chunk per evidence")
    groups = read_rows(SOURCE)
    rows = expand(
        groups, set(passages), {normalize(r["query"]) for r in read_rows(GOLD)}, allow_synthetic
    )
    print("Preparing", len(rows), "queries", flush=True)
    pairs = []
    for start in range(0, len(rows), 32):
        batch = rows[start : start + 32]
        vectors = await index.embedder.embed([row["query"] for row in batch])
        for row, v in zip(batch, vectors, strict=True):
            bm = search.lexical.search(row["query"], top_k=len(passages))
            dense = search.dense.store.search(v, top_k=len(passages))
            rankings = dict(
                bm25=bm[:20],
                vector=dense[:20],
                rrf=reciprocal_rank_fusion([bm[:20], dense[:20]], k=60)[:20],
            )
            if row["split"] == "train":
                rankings["pool"] = reciprocal_rank_fusion([bm, dense], k=60)
            row["rankings"] = {
                name: [c.metadata["evidence_id"] for c in hits] for name, hits in rankings.items()
            }
            row["index_version"] = snap.version
            if row["split"] == "train":
                pairs.extend(mine(row, passages))
    for name, items in (("queries", rows), ("pairs", pairs)):
        (ROOT / f"{name}.jsonl").write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items), encoding="utf8"
        )
    (ROOT / "snapshot.json").write_text(
        json.dumps(
            dict(version=snap.version, model=snap.model, passages=passages, groups=groups),
            ensure_ascii=False,
        ),
        encoding="utf8",
    )
    print(snap.version, len(pairs), "training pairs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-synthetic", action="store_true")
    asyncio.run(prepare(parser.parse_args().allow_synthetic))
