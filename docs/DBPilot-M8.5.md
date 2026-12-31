# M8.5 第一至四批 · Windows 本地 ShopLab

第四批可通过 [业务实验室与自动评测](DBPilot-M8.5-console.md) 在网页控制流量、启动故障、复测恢复情况和导出报告。

第三批的[隔离故障实验与联合诊断](DBPilot-M8.5-experiments.md)可单独运行。首次试用建议选 hot 场景。

在 DBPilot 仓库根目录用 PowerShell 操作。业务数据为程序生成的合成数据，实际保存在独立的 MySQL 8 实例中。Redis 5 只作缓存。无需 GPU、Docker 或 LLM 密钥。数据库、商城、压测器和工作台独立启停。商城及压测命令见第二批。

## 已初始化的机器

```powershell
.\.venv\Scripts\python.exe -m shoplab.cli status
.\.venv\Scripts\python.exe -m shoplab.cli verify
```

如已停止，先执行下方的 start。两个服务以本地进程运行，未注册为开机服务。停止时通过认证并核对实例目录后，向两个实例发送正常关闭命令。

```powershell
.\.venv\Scripts\python.exe -m shoplab.cli stop
.\.venv\Scripts\python.exe -m shoplab.cli start
.\.venv\Scripts\python.exe -m shoplab.cli warmup
```

MySQL 在重启后保留业务数据。Redis 在关闭后不保存缓存，warmup 从 MySQL 读取商品 ID 最小的 20%，写入 shoplab:product:{id}，有效期 3600 到 4199 秒。缓存过期后可再次预热。

## 新机器首次运行

安装 Windows MySQL 8 和 Redis 5 可执行文件。将 mysqld.exe 加到 PATH 或设置 SHOPLAB_MYSQL_EXE，按机器实际情况修改下方路径。不要与 M3 临时实验同时占用相同端口。

```powershell
uv sync --frozen --extra dev --extra live --inexact --python 3.12
$env:DBPILOT_REDIS_EXE="D:\Redis-x64-5.0.14.1\redis-server.exe"
.\.venv\Scripts\python.exe -m shoplab.cli init
.\.venv\Scripts\python.exe -m shoplab.cli seed --scale small --seed 42
.\.venv\Scripts\python.exe -m shoplab.cli warmup
.\.venv\Scripts\python.exe -m shoplab.cli verify
```

init 在 data/local/shoplab 创建实例、随机凭据、数据库及八张表，重复执行保留现有记录。私有配置、日志和数据文件由 data/local/ 的 Git 忽略规则覆盖。不要分享这个目录。

| 服务 | 连接信息 | 权限 |
|---|---|---|
| MySQL 8 | 127.0.0.1 端口 13306，库 shoplab | shop_app 读写，shop_seed 初始化，shop_experiment 查询业务数据，shop_control 关闭实例 |
| MySQL 观测 | 同一实例，账号 dbpilot | 只能读取 performance_schema.global_status 和 data_lock_waits 两张监控表 |
| Redis 5 | 127.0.0.1 端口 16379，库 0 | 单密码模式，无用户名和独立只读 ACL，限本机实验 |

用图形客户端查看订单时，建议使用 shop_experiment，密码取自本机 data/local/shoplab/credentials.json 中的同名字段。Redis 密码在 redis 字段。不要把口令放入命令行、截图或版本库。

```sql
SELECT status, COUNT(*) AS orders_count, SUM(total_amount) AS amount
FROM shoplab.orders GROUP BY status;

SELECT o.order_no, o.status, p.name, i.quantity, i.unit_price
FROM shoplab.orders o JOIN shoplab.order_items i ON i.order_id=o.id
JOIN shoplab.products p ON p.id=i.product_id
WHERE o.id=1;
```

## 数据约定和重跑

mini、small、standard、large 分别对应 1 万、10 万、100 万、500 万笔订单。后两档尚未做容量和耗时验证。每笔订单有三种不同商品，约 80% 的明细集中于前 20% 的商品。每 100 笔中包含 30 笔已支付、50 笔已完成、10 笔已取消、10 笔待支付。每条明细扣减库存，取消时增加一条回补流水。金额用整数分生成，以 DECIMAL 存储。

seed.json 保存规模、种子和首次导入日期。每 1000 笔订单在同一个事务中写入所有相关记录并更新库存。中断后按原参数再运行 seed 即可从已提交批次继续。保持相同日期及种子可复现数据。verify 允许新增业务订单，检查八表数量、金额、支付、库存流水及余额，并调用四个 DBPilot 实时探针。Redis 慢日志为空属于正常情况。

**重置会删除全部八张业务表中的记录、商品缓存、热榜和购物车。** 仅在确定需要更换数据集并停止业务写入后使用，命令为 `python -m shoplab.cli reset --confirm shoplab`。随后重新 seed 并 warmup。

## 连接 DBPilot 工作台

在新的 PowerShell 中运行以下命令，只为当前进程加载观察凭据。已有工作台需要使用新配置重新启动。工作台的 DATABASE_URL 仍指向平台自身数据库。

```powershell
Remove-Item Env:DBPILOT_REDIS_USER -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m uvicorn app.asgi:app --env-file data/local/shoplab/live.env --host 127.0.0.1 --port 8000
```

Redis 5 需要空用户名，启动前请确保父进程没有预设 DBPILOT_REDIS_USER。实时采样使用 orders-lab 或 cache-lab，令牌取自本地 live.env 中的 DBPILOT_LIVE_TOKEN。工作台验证方法见 [M3](DBPilot-M3.md)。启动商城后 18081 提供真实应用连接池探针。verify 直接使用探针，无需启动 HTTP 服务。

## 独立集成测试

```powershell
$env:SHOPLAB_TEST_WINDOWS="1"
$env:DBPILOT_REDIS_EXE="D:\Redis-x64-5.0.14.1\redis-server.exe"
.\.venv\Scripts\python.exe -m pytest tests/shoplab -q
```

该测试使用随机端口和临时目录，在 mini 数据集上检查续跑、重启、权限、预热及重置。
## 第二批 · 业务服务与用户模拟器

在 DBPilot 目录中打开两个 PowerShell 终端。服务为受信任的单机实验设计，使用合成用户 ID，无登录、真实支付或外部支付调用。不要向局域网或公网开放。先确认数据库已初始化并有数据。已有业务写入后不需要重新 seed。

**终端一**  启动服务，保持窗口打开。默认连接池上限 10，允许 1 至 50。

```powershell
.\.venv\Scripts\python.exe -m shoplab.cli start
.\.venv\Scripts\python.exe -m shoplab.cli serve --pool-size 10
```

访问 [商城接口文档](http://127.0.0.1:18081/docs)、[商品 1](http://127.0.0.1:18081/products/1)、[连接池](http://127.0.0.1:18081/pool) 和 [运行指标](http://127.0.0.1:18081/metrics)。如要联合采样，按上文在另一终端加载 live.env 启动 DBPilot，使用 orders-lab。不要同时启动旧的 dbpilot_pool 示例。

**终端二**  下列命令会在实验库中新增订单、写入支付、扣减库存并改变缓存。先用短时低负载确认效果。压测结束后仍会保留写入结果。

```powershell
.\.venv\Scripts\python.exe -m shoplab.cli load --scenario normal --concurrency 10 --duration 30 --rps 50
.\.venv\Scripts\python.exe -m shoplab.cli verify
```

Ctrl+C 可提前停止模拟。按压测、商城、数据库的顺序停止，商城在终端一用 Ctrl+C 退出。停止数据库使用上文 stop 命令。重置前务必先停压测和商城。

| 场景 | 默认用户数 | 秒 | 行为 |
|---|---:|---:|---|
| daily | 5 | 60 | 日常访问 |
| normal | 20 | 120 | 混合业务 |
| peak | 50 | 120 | 更多混合用户 |
| flash | 100 | 30 | 反复购买商品 1 并支付 |
| step | 100 | 120 | 分四段升至 5、20、50、最大用户数 |
| burst | 100 | 90 | 5、最大用户数、5 |

所有场景限制 1 到 100 个用户、1 到 600 秒、每个压测进程最多每秒 300 个业务请求。默认目标上限每秒 100 次，不含指标采样。用户数代表独立会话数，实际在途请求还取决于限速、等待时间及接口延迟。混合用户保留当前商品和最近一笔待支付订单，在浏览、搜索、购物车、下单、查询历史、支付之间随机选择。约八成商品选择来自前两成商品。每次暂停 30 到 180 毫秒。--seed 控制行为随机序列，订单与支付使用新的唯一请求号。flash 重复运行可能耗尽库存，409 表示业务冲突，测试报告按失败统计。

### 接口清单

| 方法与路径 | 输入或含义 |
|---|---|
| GET /products | 可选 category_id、after、limit |
| GET /products/search | q 为商品名称关键字 |
| GET /products/hot | 访问量前 20 的商品 ID 和次数，商品详情及加购都会计入 |
| GET /products/{product_id} | Redis 未命中时查询 MySQL 并缓存，Redis 不可用时回源 |
| POST /cart/items | JSON 字段 user_id、product_id、quantity，数量累加，购物车有效期一天 |
| GET /cart | user_id |
| GET /orders | user_id，可选 before、limit |
| GET /orders/{order_id} | user_id |
| POST /orders | user_id、request_id 和 items 数组，按提交的商品清单结算，购物车独立保留 |
| POST /orders/{order_id}/pay | user_id、request_id，模拟支付 |
| POST /orders/{order_id}/cancel | user_id，仅待支付订单可取消，重复取消不再回补 |
| GET /pool | active、limit、waiters |
| GET /metrics | 服务累计请求、缓存、交易及连接池指标 |

所有写请求使用 application/json。下单和支付分别使用全局唯一 request_id，支持 1 至 40 位小写字母、数字、下划线和短横线。重试同一次操作时保持原值。下单按商品 ID 升序执行条件扣减，任一商品库存不足会回滚整笔事务。支付和取消通过订单行锁互斥。

```json
{"user_id":1,"request_id":"demo-001","items":[{"product_id":1,"quantity":2}]}
```

### 如何看报告

每秒打印累计统计与当前连接池状态，结束后输出 JSON。QPS 统计全部业务请求，TPS 统计成功的下单、支付和取消请求。成功率以 2xx 计，超时率按 HTTP 客户端超时计。均值覆盖本轮，P50/P95/P99 使用最近 10000 个样本。耗时包含最后在途请求的收尾时间。出现失败时压测命令以非零状态退出。

服务端 /metrics 从进程启动起累计，hit_pct 是进程累计命中率。最终 app_events 为本轮前后服务计数差，cache_hit_pct 仅按该窗口内商品缓存访问量计算，无访问时为 null。其他客户端同时访问也会计入服务端指标。peak_active、peak_waiters 来自定期采样，短时峰值可能落在采样间隔内。

上文的 SHOPLAB_TEST_WINDOWS 测试也会在随机端口启动真实 HTTP 服务，验证最后一件库存竞争、幂等重试、事务回滚、支付与取消争用、两类并发流量、DBPilot 连接池探针和压测后全量对账。
