import math
from collections import Counter, deque
from time import perf_counter


class Stats:
    """Lifetime counters with bounded recent latency samples."""

    def __init__(self):
        self.start = perf_counter()
        self.samples = deque(maxlen=10000)
        self.routes = Counter()
        self.failures = Counter()
        self.duration = 0.0
        self.total = self.ok = self.transactions = self.created = 0

    def record(self, route, status, ms):
        self.total += 1
        self.duration += ms
        self.samples.append(ms)
        self.routes[route] += 1
        if isinstance(status, int) and 200 <= status < 300:
            self.ok += 1
            if route in {
                "POST /orders",
                "POST /orders/{order_id}/pay",
                "POST /orders/{order_id}/cancel",
            }:
                self.transactions += 1
                self.created += int(route == "POST /orders")
        else:
            self.failures[f"{route} {status}"] += 1

    def summary(self):
        seconds = max(0.001, perf_counter() - self.start)
        times = sorted(self.samples)
        return dict(
            seconds=round(seconds, 2),
            requests=self.total,
            successes=self.ok,
            qps=round(self.total / seconds, 2),
            tps=round(self.transactions / seconds, 2),
            orders_per_second=round(self.created / seconds, 2),
            success_pct=round(100 * self.ok / max(1, self.total), 2),
            timeout_pct=round(
                100
                * sum(n for key, n in self.failures.items() if key.endswith(" timeout"))
                / max(1, self.total),
                2,
            ),
            mean_ms=round(self.duration / max(1, self.total), 2),
            **{
                f"p{q}_ms": round(times[math.ceil(len(times) * q / 100) - 1], 2) if times else 0
                for q in (50, 95, 99)
            },
            routes=dict(self.routes),
            errors=dict(self.failures),
        )
