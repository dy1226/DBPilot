"""In-process Prometheus metrics. Redis is not required for this."""

from prometheus_client import Counter, Histogram

LLM_TOKENS = Counter("dbpilot_llm_tokens_total", "Provider-reported tokens", ["stage", "kind"])
LLM_CALLS = Counter("dbpilot_llm_calls_total", "Logical model requests", ["stage", "status"])

REQUESTS = Counter(
    "dbpilot_requests_total",
    "Chat requests",
    ["strategy", "intent", "status"],
)
REQUEST_LATENCY = Histogram(
    "dbpilot_request_latency_seconds",
    "End-to-end chat latency",
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16),
)
ROUTING = Counter("dbpilot_routing_total", "DBPilot routing decisions", ["strategy"])
