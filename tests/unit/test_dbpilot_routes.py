from collections import Counter

import pytest
from pydantic import ValidationError

from app.providers.dbpilot_intent import Route, rules
from scripts.dbpilot_routes import dataset


def test_split_and_shape():
    rows = list(dataset())
    assert Counter(s for _, s, _, _ in rows) == {"train": 126, "dev": 18, "test": 36}
    assert set(Counter(t.intent for _, _, _, t in rows).values()) == {30}
    assert rules("过去30分钟 Redis 淘汰数多少").window_minutes == 30
    assert rules("30分钟前 Redis 淘汰数多少").window_minutes is None
    assert rules("如何清缓存").intent == "knowledge_qa"
    assert rules("立即清缓存").intent == "operation_request"


@pytest.mark.parametrize(
    "bad",
    [
        {"sql": "query"},
        {"intent": "exec"},
        {"window_minutes": -1},
        {"target_alias": "redis://local"},
        {"window_minutes": "30"},
    ],
)
def test_reject_invalid_model_slots(bad):
    with pytest.raises(ValidationError):
        Route.model_validate({**rules("MySQL").model_dump(), **bad})
