# 窗口命中率与冷启动

用同一窗口内 keyspace_hits 的增量除以 keyspace_hits 与 keyspace_misses 增量之和。分母为零时命中率未知。缓存刚重启、请求转向新分片或访问集合改变都可能增加未命中，需对照运行时长和路由变更。
