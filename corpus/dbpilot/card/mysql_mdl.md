# 元数据锁的等待方和持有方

变更表结构卡住时，检查 performance_schema.metadata_locks。按对象类型、库表名匹配 LOCK_STATUS 为 PENDING 的请求和 GRANTED 的持有记录。用 OWNER_THREAD_ID 关联线程并检查锁模式兼容性。不能把所有已授予记录都当作阻塞者。
