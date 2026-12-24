# 新客户端遭到拒绝

Redis 在客户端数量达到 maxclients 上限时会拒绝新连接。对照 connected_clients、maxclients 和 rejected_connections 在故障时刻的变化。当前连接数已经回落时要查看历史峰值，客户端数也不等于正在执行命令的数量。
