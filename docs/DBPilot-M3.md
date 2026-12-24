# M3 本地数据库诊断实验

实时模式默认关闭。回放传 replay_id，实时诊断传 target_id，两者互斥。服务端只连接 127.0.0.1 上的预设端口，模型不能提供主机、SQL 或 Redis 命令。诊断使用规则和观测值，检索用于提供手册引用。

## Windows 一次性实验

在仓库根目录打开 PowerShell，确保 mysqld 在 PATH 中。以下路径对应本次验证机器。

~~~powershell
uv sync --frozen --extra dev --extra live --inexact --python 3.12
$env:DBPILOT_REDIS_EXE="D:\Redis-x64-5.0.14.1\redis-server.exe"
uv run --no-sync python -X utf8 -m scripts.dbpilot_windows_lab
~~~

[实验脚本](../scripts/dbpilot_windows_lab.py) 使用新建的临时目录、随机端口、独立口令和内存 SQLite。mysqld 忽略默认配置文件。只有测试夹具在临时数据库里写入测试行和短期键，两个事务均回滚。脚本结束时关闭本次启动的进程并清理临时数据。该方式不保留常驻 API 和历史报告。

本机验证版本为 MySQL Community 8.0.37 和 Windows Redis 5.0.14.1。Redis 5 使用临时密码隔离，不支持 Redis 7 的细粒度 ACL，因此需依赖采集代码限制命令。MySQL 观测账号仅获准查询两个 Performance Schema 表。行锁实验使用独立测试账号。

| 验证项目 | 实测结果 |
|---|---|
| 实例和应用池 | MySQL 始终为 3/151 个连接。池活跃 0/2 → 2/2 → 0/2，等待者 0 → 1 → 0，只有中间阶段返回 pool_wait |
| 锁冲突 | 同一行的两个事务产生等待，锁等待边数 0 → 1 → 0 |
| Redis 自然过期 | 窗口增量 0 → 1 → 0，没有误报容量淘汰 |
| 慢日志 | 临时实例阈值为 0，验证汇总非空且不返回测试键名 |
| 离线降级 | 依次停止池服务、Redis、MySQL，各探针均返回 unavailable |

## Docker Compose 实验环境

[compose.lab.yml](../compose.lab.yml) 提供 MySQL 8.4 和 Redis 7.2 两个临时数据源，端口仅映射到回环地址。API 和池服务运行在主机。当前机器没有 Docker，仅验证了 YAML 解析，容器启动待验证。实验数据不持久保存。

先安装上一节的 Python 依赖。以下命令在同一 PowerShell 会话中运行，口令仅用于一次性实验，勿提交到仓库。

~~~powershell
$env:DOMAIN="dbpilot"
$env:DBPILOT_BACKEND="offline"
$env:DBPILOT_LIVE="true"
$env:DATABASE_URL="sqlite+aiosqlite:///./data/local/dbpilot.db"
$env:DBPILOT_LIVE_TOKEN = python -c "import secrets;print(secrets.token_hex(32))"
$env:DBPILOT_MYSQL_PASSWORD = python -c "import secrets;print(secrets.token_hex(24))"
$env:DBPILOT_REDIS_PASSWORD = python -c "import secrets;print(secrets.token_hex(24))"
docker compose -f compose.lab.yml up -d --wait
uv run --no-sync python -X utf8 -m scripts.dbpilot_live_demo
~~~

演示程序在 18081 端口临时提供一个真实的 aiomysql 应用池。它占用自己创建的两个连接，让第三个任务排队，再释放连接，验证诊断报告和查询接口。结束后池服务关闭，两台数据库容器保留。实验完成后使用同一 Compose 文件执行 down 停止临时容器。

持续调试时，使用同一组环境变量分别运行下列两个前台服务。池服务和演示程序不能同时占用同一个端口。

~~~powershell
uv run --no-sync python -m scripts.dbpilot_pool
uv run --no-sync uvicorn app.asgi:app --host 127.0.0.1 --port 8000
~~~

## 接口与观测范围

POST /api/v1/chat 与 /api/v1/chat/stream 使用相同校验。实时调用需要 Authorization 请求头，值为 Bearer 加空格及 DBPILOT_LIVE_TOKEN，令牌至少 24 个字符。通过 GET /api/v1/diagnoses/{run_id} 查询已保存的报告及引用，同样需要令牌。实验使用单一固定主体，客户端 user_id 不作为实时授权依据，不适合多人生产服务。

~~~json
{"message":"检查 MySQL 连接池等待","target_id":"orders-lab"}
~~~

| 目标与问题 | 只读探针 | 含义 |
|---|---|---|
| orders-lab，MySQL 连接超时 | mysql.connection_summary + app.pool_summary | 实例两次采样，应用池在窗口末尾采样。观测连接自身也计入实例连接数 |
| orders-lab，MySQL 当前锁等待 | mysql.lock_summary | 当前等待边和阻塞事务数量，不读取 SQL 正文 |
| cache-lab，Redis 缓存命中率下降 | redis.memory_summary | 内存字节、上限、策略、命中、未命中、过期和淘汰增量 |
| cache-lab，Redis 慢日志 | redis.latency_summary | 最近至多 16 条保留记录的条数和最长微秒耗时，不能据此确认当前窗口根因 |

[探针实现](../app/infra/live.py) 采用有界采样，DBPILOT_SAMPLE_MS 默认 1000，可设 100–5000。计数回退或 Redis 启动 ID 变化标为 stale。不可达、权限不足和空慢日志分别用 unavailable、denied、empty 表示。no_signal 只代表这次采样未发现目标信号。没有历史时序库，不能追溯过去时段。

[0003 迁移](../alembic/versions/0003_live.py) 新增 diagnosis_runs 和 observations。采集前结束平台会话事务，报告、引用、观测和对话在同一事务内保存，实时请求的用户消息仅保存占位符。支持 completed 与 partial 两种结果，尚不支持中断任务恢复。默认本地启动沿用 SQLAlchemy create_all。迁移测试在独立 SQLite 上验证 0002 → 0003 → 0002，并核对旧行保留。请勿在未纳入 Alembic 管理的已有库上重复建表。

回归命令为 `uv run --no-sync python -m pytest tests/integration/test_live_diagnostics.py -q`。这些测试使用替身覆盖鉴权、路由、SSE、故障降级、报告查询、计数回退和迁移。实际服务联调使用第一节的脚本。
