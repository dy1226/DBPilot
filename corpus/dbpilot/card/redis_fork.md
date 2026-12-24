# 持久化期间的延迟尖峰

Redis 后台持久化创建子进程时可能出现暂停。将 latest_fork_usec 和 total_forks 的变化与 RDB 快照、AOF 重写时间及客户端尾延迟对齐。最近一次 fork 耗时不是整个历史窗口的最大值，错位样本不能用来断言因果。
