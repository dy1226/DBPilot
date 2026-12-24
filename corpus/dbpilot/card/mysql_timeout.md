# 锁等待超时 1205

ERROR 1205 Lock wait timeout exceeded 表示等待超过阈值。innodb_lock_wait_timeout 影响 InnoDB 行锁等待。默认情况下等待超时通常只回滚当前语句，需核对 innodb_rollback_on_timeout 以及应用事务边界。超时本身不能证明死锁。
