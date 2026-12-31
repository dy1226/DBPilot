"""Shared definitions for new and previously observed metrics."""

from app.infra.live import CONNECTIONS, LATENCY, LOCKS, MEMORY, POOL

FIELDS = {
    "connected": (CONNECTIONS, "connected", "当前连接数"),
    "waiters": (POOL, "waiters", "连接池等待人数"),
    "evicted_keys": (MEMORY, "evicted_delta", "采样窗口淘汰数"),
    "expired_keys": (MEMORY, "expired_delta", "采样窗口过期数"),
    "wait_edges": (LOCKS, "wait_edges", "锁等待关系数"),
    "entries": (LATENCY, "entries", "已读取慢日志条数"),
}
