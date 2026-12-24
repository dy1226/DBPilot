from collections import Counter
from pathlib import Path

import pytest

from app.agents.dbpilot.graph import classify
from app.core.enums import IntentLabel
from app.retrieval.dbpilot_index import read_corpus
from scripts.dbpilot_compare import metrics
from scripts.dbpilot_mine import GOLD, SOURCE, expand, mine, read_rows


def test_frozen_groups():
    groups = read_rows(SOURCE)
    ids = {chunk.metadata["evidence_id"] for chunk in read_corpus(Path("corpus/dbpilot"))}
    held = {row["query"] for row in read_rows(GOLD)}
    with pytest.raises(ValueError, match="Review required"):
        expand(groups, ids, held)
    data = expand(groups, ids, held, True)
    assert Counter(row["split"] for row in data) == {"train": 576, "dev": 18, "test": 18}
    assert len({r["qid"] for r in data}) == len(data)
    assert len({r["query"] for r in data}) == len(data)


@pytest.mark.parametrize(
    "failure", ["duplicate", "overlap", "unknown", "conflict", "sensitive", "near"]
)
def test_invalid_groups(failure):
    groups = read_rows(SOURCE)
    ids = {g["positive"] for g in groups}
    if failure == "duplicate":
        groups.append(groups[0])
    elif failure == "overlap":
        groups[0]["negatives"].append(groups[-1]["positive"])
    elif failure == "unknown":
        groups[0]["negatives"].append("unknown#main")
    elif failure == "conflict":
        groups[0]["negatives"].append(groups[0]["positive"])
    elif failure == "sensitive":
        groups[0]["questions"].append("password=fixture")
    else:
        groups[-1]["questions"].append(groups[0]["questions"][0] + "呢")
    with pytest.raises(ValueError):
        expand(groups, ids, set(), True)


def test_only_zero_is_negative():
    row = dict(
        split="train",
        qid="q",
        query="test",
        labels={"pos": 2, "partial": 1, "a": 0, "b": 0, "c": 0},
        rankings={"pool": ["unknown", "partial", "b", "c", "a"]},
    )
    pairs = mine(row, {"pos": "positive", "b": "second", "c": "third"})
    assert [(p["passage"], p["label"]) for p in pairs] == [
        ("positive", 1),
        ("second", 0),
        ("third", 0),
    ]
    row["split"] = "test"
    assert metrics(row, "pool")["mrr@5"] == 0
    assert metrics(row, "pool")["recall@20"] == 0.5
    with pytest.raises(ValueError):
        mine(row, {})


@pytest.mark.parametrize(
    "query", ["PSYNC 为什么不成功", "Replica_IO_Running 是什么", "Redis maxclients 如何排查"]
)
def test_cards_are_qa(query):
    assert classify({"user_query": query})["intent"].label == IntentLabel.KNOWLEDGE_QA
