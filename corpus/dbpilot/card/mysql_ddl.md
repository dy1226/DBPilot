# 事务结束与表结构变更

普通查询在显式事务中也可能持有表的元数据锁直到事务结束。一个 SELECT 已返回但未提交的事务可以阻塞 ALTER TABLE。出现 Waiting for table metadata lock 时，检查访问同一对象的长事务以及提交时间，行锁视图为空不能排除这种等待。
