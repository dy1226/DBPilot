"""Build synthetic dialogue data and benchmark isolated routing providers."""

import argparse
import asyncio
import json
import math
import time
from pathlib import Path

from app.config.settings import Settings
from app.providers.dbpilot_intent import SYSTEM, ModelIntent, Route, RuleIntent
from app.providers.deepseek import DeepSeekProvider

SOURCE = Path("datasets/dbpilot/intent/groups.jsonl")
OUT = Path("data/local/m5")


def dataset():
    groups = set()
    seen = set()
    for line in SOURCE.read_text(encoding="utf8").splitlines():
        row = json.loads(line)
        if row["group"] in groups or row["split"] not in ("train", "dev", "test"):
            raise ValueError("Duplicate group or invalid split")
        groups.add(row["group"])
        target = Route.model_validate(row["target"])
        for text in row["inputs"]:
            key = "".join(text.lower().split())
            if not key or key in seen:
                raise ValueError(f"Duplicate seed {text}")
            seen.add(key)
            yield row["group"], row["split"], text, target


def build():
    prefixes = [
        "",
        "值班反馈，",
        "这边有个问题，",
        "麻烦了，",
        "请看，",
        "请处理一下，",
        "同事说，",
        "有个工单，",
        "线上反馈，",
        "请关注，",
    ]
    with (OUT / "train.jsonl").open("w", encoding="utf8") as f:
        for group, split, text, target in dataset():
            if split != "train":
                continue
            for prefix in prefixes:
                messages = [
                    dict(role="system", content=SYSTEM),
                    dict(role="user", content=prefix + text),
                    dict(role="assistant", content=target.model_dump_json()),
                ]
                print(json.dumps(dict(group=group, messages=messages), ensure_ascii=False), file=f)


def summary(rows):
    labels = sorted({r["gold"]["intent"] for r in rows})
    recall = {}
    f1 = []
    for label in labels:
        actual = sum(r["gold"]["intent"] == label for r in rows)
        predicted = sum(r["pred"].get("intent") == label for r in rows)
        tp = sum(r["gold"]["intent"] == label == r["pred"].get("intent") for r in rows)
        recall[label] = round(tp / actual, 4)
        f1.append(2 * tp / (actual + predicted))
    n = len(rows)
    slots = ("component", "target_alias", "metric", "window_minutes")
    return dict(
        macro_f1=round(sum(f1) / len(f1), 4),
        recall=recall,
        valid=sum(bool(r["pred"]) for r in rows) / n,
        slots=sum(
            bool(r["pred"]) and all(r["pred"][k] == r["gold"][k] for k in slots) for r in rows
        )
        / n,
        p95_ms=sorted(r["ms"] for r in rows)[math.ceil(0.95 * n) - 1],
    )


async def run(llm, split):
    OUT.mkdir(parents=True, exist_ok=True)
    build()
    settings = Settings(llm_max_retries=1, llm_timeout_seconds=15)
    client = DeepSeekProvider(settings) if llm else None
    provider = ModelIntent(client) if client else RuleIntent()
    rows = []
    try:
        for group, part, text, target in dataset():
            if part != split:
                continue
            start = time.perf_counter()
            try:
                result = (await asyncio.wait_for(provider.predict(text), timeout=20)).model_dump()
            except ValueError:
                result = {}
            rows.append(
                dict(
                    group=group,
                    input=text,
                    gold=target.model_dump(),
                    pred=result,
                    ms=round((time.perf_counter() - start) * 1000, 4),
                )
            )
    finally:
        if client:
            await client.aclose()
    name = settings.deepseek_model if llm else "rules"
    report = dict(
        model=name, summary=summary(rows), tokens=getattr(provider, "tokens", 0), rows=rows
    )
    print(name, report["summary"], report["tokens"])
    (OUT / f"{'llm' if llm else 'rules'}-{split}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--llm", action="store_true")
    parser.add_argument("--split", choices=["dev", "test"], default="test")
    args = parser.parse_args()
    asyncio.run(run(args.llm, args.split))
