# 复制接收线程与上游连接

在副本查看 SHOW REPLICA STATUS。Replica_IO_Running 为 Connecting 或 No 时，检查 Last_IO_Error、连接配置、上游可达性和源端日志位置。接收线程把源端事件写入中继日志，与执行中继事件的应用线程职责不同。
