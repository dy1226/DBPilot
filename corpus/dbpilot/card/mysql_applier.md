# 中继日志已到达但未回放

Replica_IO_Running 为 Yes 而 Replica_SQL_Running 为 No 时，接收线程可能仍在拉取事件，但副本停止应用变更。核查 Last_SQL_Error 和复制工作线程状态，定位失败事务。不可仅凭接收正常判定读副本数据新鲜。
