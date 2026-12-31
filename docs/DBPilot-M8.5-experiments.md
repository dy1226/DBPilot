# M8.5 第三批 · 隔离故障实验与联合诊断

## 首次体验

在 Windows 的 DBPilot 项目根目录使用 PowerShell。依赖与 [ShopLab 初始化](DBPilot-M8.5.md) 相同。已运行第一批环境时会自动读取 Redis 可执行文件路径。新机器请先设置 DBPILOT_REDIS_EXE。实验不会启动或停止原有商城服务。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m shoplab.cli experiment --scenario hot --duration 60 --recovery 45 --workbench
```

1. 等终端显示 START hot。启动阶段会新建 MySQL 8、Redis 5、1 万笔种子订单、4 个连接的业务池和内存中的 DBPilot 会话库。
2. 打开 [实验工作台](http://127.0.0.1:28000/)，选择实时采样和商城联合诊断。终端的 Live profile 指向本次临时 live.env，在本机查看其中的 DBPILOT_LIVE_TOKEN 并填入令牌框。不要分享该文件。
3. 发送“为什么现在下单这么慢？”。观察同一商品并发更新数、锁等待、池状态及事务时长。报告会显示四份排障手册的引用。
4. 终端出现 RESULT 后，在**同一会话、同一目标**发送“现在恢复了吗？”。此时会重新采样并对比未过期的前一轮指标。等待期结束后实验工作台自动关闭。

不加 --workbench 时也会通过 DBPilot 的 /api/v1/chat 自动执行基线检查、故障诊断和同会话复测。无需联网、GPU 或模型密钥。自动实验强制关闭外部模型，默认诊断由 LangGraph、手册检索、并发探针和本地规则完成。场景名和期望标签只用于实验侧调度与核对，Agent 每次收到相同的业务问题。

## 一次验证所有场景

```powershell
.\.venv\Scripts\python.exe -X utf8 -m shoplab.cli experiment --scenario all --duration 4 --recovery 0
```

每个 RESULT 行依次为场景、诊断、复测结论。只有初始基线为 no_signal、每个故障符合期望、复测均为 no_signal 才正常通过。机器负载、并发访问或定时器抖动可能改变结果。自动比较时不建议同时手动操作。--duration 每个场景 4 至 120 秒，--recovery 为复测后额外保留的 0 至 120 秒。

| 场景 | 注入方式 | 预期判断与关键证据 |
|---|---|---|
| pool | 暂借全部业务连接，发起商品列表查询 | pool_wait，池满、排队、实例有余量 |
| lock | 暂持库存行锁，让一个真实下单请求等待 | lock_wait，存在等待边 |
| hot | 暂持库存行锁，多个下单请求更新同一商品 | hot_inventory，同商品并发与锁等待同时出现 |
| connections | 额外打开受限数量的空闲连接，预留四个槽位 | connection_pressure，实例连接达到九成，不能推断已拒绝连接 |
| eviction | 暂时降低实验 Redis 内存上限，循环写入有限的临时键 | eviction，淘汰增量大于零 |
| expiration | 批量设置商品短 TTL，再并发读取 | cache_avalanche，集中到期、回源及实例语句活动重合 |
| redis-slow | 临时调整慢日志阈值，排序固定大小的测试列表 | slow_commands，仅计算本窗口新增慢日志 |
| offline | 关闭临时 Redis 后再重启 | redis_unavailable，应用缓存错误和两项不可达同时出现 |
| slow-sql | 专属会话设置 5 ms 慢查询阈值并执行有时间限制的聚合 | slow_sql，慢查询增量、顺序读和 SQL 指纹 |
| scan | 重复执行未索引字段的固定筛选查询 | full_scan，全表扫描与顺序读增加 |
| breakdown | 移除一个热点商品缓存，立即并发读取 | cache_breakdown，同一商品多个回源请求重叠 |
| penetration | 反复查询不存在的商品 | cache_penetration，未命中后仍查不到商品 |

## 边界与清理

- 临时服务仅绑定 127.0.0.1，MySQL 23306、Redis 26379、商城 28081、可选工作台 28000。固定端口冲突时先检查占用，程序不接管已有实例。
- 临时目录在 data/local/fault-* 下。正常结束或按一次 Ctrl+C 后等待退出，程序释放连接、恢复配置、关闭临时实例并清理目录。强制结束进程或断电可能留下临时进程及目录，需要按实例路径核实。不要停止常驻 13306、16379 实例。
- 诊断工具没有控制实验的入口。观测用户只读，实验增加的 MySQL 授权仅覆盖 Performance Schema 的统计列，不授予业务表、SQL 文本或命令执行权限。Redis 5 只有实例密码，命令范围由探针代码约束。
- 实验使用同一组临时实例连续执行，锁释放后在途订单可能提交，恢复指观测信号消退。Redis 重启后缓存可能为冷数据。结束时整个临时环境销毁。
- no_signal 表示本窗口有业务请求且没有匹配的异常信号。恢复期主要有商品读取流量，不能单独证明下单全链路恢复。没有完成请求、计数器回退、缺失证据时不会直接报正常。
- 自动报告中的平均时延按整数毫秒截取，P95 为直方图上界，只统计本窗口已完成请求。等待中的请求要结合锁、连接池和同商品更新数解读。MySQL Questions 包含探针产生的语句。指纹来自总耗时前 128 项内窗口平均耗时最高的条目，展示前 12 个十六进制字符。Redis 最多检查最近 32 条慢日志。扫描和缓存异常使用实验阈值，相关信号不能证明唯一根因。

## 常驻商城联合诊断

第一、二批的商城也能使用基础联合采样。先启动商城和低速业务流量，在单独的 PowerShell 窗口执行以下命令。不要给常驻实验的旧账号开启 DBPILOT_SHOPLAB_DIGEST，它没有扩展列权限。

```powershell
$env:DBPILOT_AGENT="true"
$env:DBPILOT_SHOPLAB="true"
Remove-Item Env:DBPILOT_REDIS_USER -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m uvicorn app.asgi:app --env-file data/local/shoplab/live.env --host 127.0.0.1 --port 8000
```

使用 orders-lab 和对应 live.env 的令牌。联合检查消耗 7 次工具额度，需将 DBPILOT_AGENT_MAX_TOOLS 配置为 7 或 8。四份手册缺失、目标不符或预算不足时不执行整组采集。单组件诊断与 A 至 F 回放保留。常驻服务沿用现有模型与实时数据外发开关，默认不开启实时模型报告。
