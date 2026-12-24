# 副本链路中断与最后通信

Redis 副本的 master_link_status 显示与主节点的连接状态。down 时对照 master_link_down_since_seconds 与 master_last_io_seconds_ago，确认链路中断时长和最近通信时刻。刚恢复连接还应确认同步是否完成。
