from app.agents.dbpilot.evidence import evaluate
from app.schemas.diagnosis import Observation
from app.tools.dbpilot import load_replays


def test_same_case_different_evidence():
    cases = load_replays()

    def decide(db, pool):
        observations = [
            Observation(
                tool="mysql.connection_summary",
                status="ok",
                values=db.samples["mysql.connection_summary"],
            ),
            Observation(
                tool="app.pool_summary", status="ok", values=pool.samples["app.pool_summary"]
            ),
        ]
        return evaluate("A", cases["A"], observations)[0].finding

    assert decide(cases["A"], cases["B"]) == "both_saturated"
    assert decide(cases["B"], cases["B"]) == "pool_wait"
    assert decide(cases["B"], cases["A"]) == "insufficient"


def test_missing_and_unavailable_observations():
    case = load_replays()["B"]
    rows = [Observation(tool=k, status="unavailable", values=v) for k, v in case.samples.items()]
    for observations in ([], rows):
        report, _ = evaluate("B", case, observations)
        assert report.confidence == "unknown" and report.missing


def test_expiration_alone_is_not_eviction():
    case = load_replays()["D"]
    row = Observation(
        tool="redis.memory_summary", status="ok", values={"expired_delta": 13, "evicted_delta": 0}
    )
    report, _ = evaluate("D", case, [row])
    assert report.finding == "insufficient"
