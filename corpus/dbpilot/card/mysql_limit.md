# 实例拒绝新连接与错误 1040

MySQL 客户端收到 ER_CON_COUNT_ERROR 或 Too many connections（1040）时，先核对目标实例和时间。比较同一启动周期内 Connection_errors_max_connections 的增量与 max_connections。计数增长支持服务器因连接上限拒绝新请求。单看当前连接低不能否认之前的峰值。
