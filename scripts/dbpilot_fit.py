"""CPU-only BGE cross-encoder head tuning with a frozen feature cache."""

import argparse
import hashlib
import json
import random
from statistics import mean

from app.retrieval.dbpilot import model_key
from eval.dbpilot_runner import GOLD, score
from scripts.dbpilot_mine import BASE, ROOT, SOURCE, expand, mine, normalize, read_rows

SEED = 42


def inputs(allow):
    snapshot = json.loads((ROOT / "snapshot.json").read_text(encoding="utf8"))
    rows = read_rows(ROOT / "queries.jsonl")
    passages = snapshot["passages"]
    groups = read_rows(SOURCE)
    expected = expand(
        groups, set(passages), {normalize(r["query"]) for r in read_rows(GOLD)}, allow
    )
    if groups != snapshot["groups"] or len(rows) != len(expected):
        raise ValueError("Regenerate frozen candidates")
    for row, original in zip(rows, expected, strict=True):
        if row["index_version"] != snapshot["version"] or any(
            row[k] != v for k, v in original.items()
        ):
            raise ValueError("Snapshot mismatch")
    pairs = [pair for row in rows if row["split"] == "train" for pair in mine(row, passages)]
    dev = [row for row in rows if row["split"] == "dev"]
    texts = [(p["query"], p["passage"]) for p in pairs]
    texts.extend((r["query"], passages[key]) for r in dev for key in r["rankings"]["rrf"])
    return texts, [p["label"] for p in pairs], dev


def features(ce, texts):
    import torch

    digest = hashlib.sha256(json.dumps([model_key(str(BASE)), 512, texts]).encode()).hexdigest()
    path = ROOT / f"features-{digest[:16]}.pt"
    if path.exists():
        return torch.load(path, weights_only=True)
    order = sorted(range(len(texts)), key=lambda i: sum(map(len, texts[i])))
    output = torch.empty(len(texts), 1, ce.model.config.hidden_size)
    with torch.no_grad():
        for start in range(0, len(order), 16):
            ids = order[start : start + 16]
            q, p = zip(*(texts[i] for i in ids), strict=True)
            tokens = ce.tokenizer(
                list(q),
                list(p),
                padding=True,
                truncation="longest_first",
                max_length=512,
                return_tensors="pt",
            )
            output[ids] = ce.model.roberta(**tokens).last_hidden_state[:, :1]
            if start % 160 == 0:
                print(start, len(order), flush=True)
    torch.save(output, path)
    return output


def fit(allow):
    import torch
    from sentence_transformers import CrossEncoder

    texts, labels, dev = inputs(allow)
    random.seed(SEED)
    torch.manual_seed(SEED)
    torch.set_num_threads(5)
    ce = CrossEncoder(str(BASE), device="cpu", max_length=512)
    ce.model.eval().requires_grad_(False)
    x = features(ce, texts)
    train_head(ce, x, labels, dev, texts)


def train_head(ce, x, labels, dev, texts):
    from copy import deepcopy

    import torch

    head = ce.model.classifier.requires_grad_(True)
    y = torch.tensor(labels)
    optimizer = torch.optim.AdamW(head.parameters(), lr=1e-5)
    history = []
    best = -1
    for epoch in range(3):
        if epoch:
            head.train()
            for ids in torch.randperm(len(y)).split(16):
                optimizer.zero_grad()
                logits = head(x[ids]).flatten()
                loss = torch.nn.functional.binary_cross_entropy_with_logits(logits, y[ids])
                loss.backward()
                optimizer.step()
        head.eval()
        with torch.no_grad():
            predictions = (
                head(x[len(y) :]).flatten().split([len(r["rankings"]["rrf"]) for r in dev])
            )
        metrics = []
        for r, values in zip(dev, predictions, strict=True):
            candidates = r["rankings"]["rrf"]
            ids = [candidates[i] for i in values.argsort(descending=True, stable=True)]
            metrics.append(score(ids, {k: v for k, v in r["labels"].items() if v > 0}))
        result = {k: mean(m[k] for m in metrics) for k in metrics[0]}
        history.append(result)
        print(epoch, result)
        if epoch and result["ndcg@5"] > best:
            best = result["ndcg@5"]
            chosen = epoch
            weights = deepcopy(head.state_dict())
    head.load_state_dict(weights)
    ce.save(str(ROOT / "tuned"))
    with torch.no_grad():
        scores = head(x[-20:]).flatten().sigmoid().tolist()
    report = dict(
        seed=SEED,
        history=history,
        epoch=chosen,
        base=model_key(str(BASE)),
        tuned=model_key(str(ROOT / "tuned")),
        probe=texts[-20:],
        scores=scores,
    )
    (ROOT / "fit.json").write_text(json.dumps(report), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-synthetic", action="store_true")
    fit(parser.parse_args().allow_synthetic)
