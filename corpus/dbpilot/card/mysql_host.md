# 单一来源主机连接被阻止

Host is blocked 涉及 MySQL 主机缓存对连续握手错误的计数。对照 performance_schema.host_cache 的 SUM_CONNECT_ERRORS 与 max_connect_errors，区分单个来源被阻止和整个实例连接数耗尽。先核实来源地址与链路异常。
