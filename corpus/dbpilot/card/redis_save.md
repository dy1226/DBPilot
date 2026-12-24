# 后台快照保存失败

Redis 报 MISCONF 且拒绝写入时，核对 rdb_last_bgsave_status、快照时间、目录可写性和磁盘余量。启用 stop-writes-on-bgsave-error 时后台快照失败会影响写入。先定位持久化错误，不应仅凭拒写判断触发了内存淘汰。
