# 慢日志的计时边界

Redis SLOWLOG GET 记录服务端命令执行耗时，单位微秒，不含向客户端传输响应的网络时间。客户端超时但慢日志为空时，核对 slowlog-log-slower-than 阈值、slowlog-max-len 保留条数和采样时间。不要据此排除排队或网络问题。
