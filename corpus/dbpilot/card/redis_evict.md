# Redis 内存淘汰策略

达到 maxmemory 限制后，maxmemory-policy 决定可淘汰键的范围。allkeys-lru 考虑整个键空间，volatile-lru 仅考虑带过期时间的键。没有合格键时写入仍可能失败。noeviction 会拒绝需要额外内存的部分写入，不主动按容量淘汰键。
