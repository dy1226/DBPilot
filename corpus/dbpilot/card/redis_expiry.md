# 区分自然过期和内存淘汰

Redis INFO stats 中 expired_keys 累计自然过期数，evicted_keys 累计因内存限制被淘汰的键数。先检查 uptime_in_seconds 和实例身份是否连续，再比较窗口增量。重启或计数回退时不能直接相减。过期集中时检查批量写入的 TTL 分布。
