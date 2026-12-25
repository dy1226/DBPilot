# M5 · 路由基线、诊断工作台和交付验证

## 三分钟演示

按 [README](../README.md) 启动 DBPilot。FastAPI 同源托管[诊断工作台](../app/console)。默认离线模式使用 BM25、哈希向量和词项重排。BGE 启用步骤见 [M4](DBPilot-M4.md)。

1. 依次运行模拟回放 A、B、C。相同的连接超时问题，A 显示实例 200/200 且新增拒绝 12 次，B 显示实例 28/200、应用池 10/10、4 人等待，C 缺少有效时间窗口和应用池信息，应停止归因。
2. 选 D 并运行，核对淘汰增量 86 和自然过期增量 0。展开知识依据查看 evidence_id 与索引版本。
3. 输入「查 Redis 淘汰数」只读取目标指标所在的观测。再试「立即清空 Redis」确认拒绝且不调用诊断工具。输入「如何清缓存」仅返回变更风险提示。
4. 按 [实时联调说明](DBPilot-M3.md) 启用实验探针和令牌后切到实时采样。令牌只保存在当前输入框，不存入浏览器持久存储。报告包含 UTC 采样时间、观测状态、缺失证据和下一步建议。令牌是本地实验凭据，未实现多租户鉴权。

SSE 使用 POST /api/v1/chat/stream。目标请求在 started 事件中预分配 run_id，节点事件只传节点名、意图与策略。工作台只显示最终 answer 中的结论和证据。已提交的实时报告可凭令牌通过 GET /api/v1/diagnoses/{run_id} 查阅。流中断会尝试查一次报告，未完成或取消的运行可能没有持久化结果。知识问答、拒绝和模拟回放不保存实时报告。

## 路由策略

[解析器](../app/providers/dbpilot_intent.py) 约束意图、组件、目标别名、窗口分钟数和指标五个字段。[图节点](../app/agents/dbpilot/graph.py) 继续校验目标、回放和可用工具。自然语言不会自动启用实时采样。缺少回放编号时保留已识别的诊断意图并追问，任务不清时返回 clarification。多指标一次只允许选一项，历史窗口和时间点都不替换为当前值。故障诊断仍需手册和实际观测。

| 组件 | 支持直接查询的指标 |
| --- | --- |
| MySQL | connected、waiters、wait_edges |
| Redis | evicted_keys、expired_keys、entries |

淘汰数和过期数取采样增量，慢日志条数受探针读取上限约束。A/B/C 没有锁等待观测，D 没有慢日志。缺测返回缺失提示，不能把缺失当作零。

## 六类意图实验

[合成种子](../datasets/dbpilot/intent/groups.jsonl) 共 60 组，六类各 30 题。按组固定为 126 条训练、18 条开发、36 条测试。仅训练种子扩写为十种口吻，生成 1,260 条 system/user/assistant 对话，assistant 为严格 JSON。数据尚未人工复核，模板扩写不增加独立场景数。将来若做监督微调，需在训练器中屏蔽 system 和 user 的损失。

~~~powershell
uv run --no-sync python -X utf8 -m scripts.dbpilot_routes --split dev
uv run --no-sync python -X utf8 -m scripts.dbpilot_routes
# 仅以下命令调用配置的外部模型，发送合成测试问题并产生 API 用量
uv run --no-sync python -X utf8 -m scripts.dbpilot_routes --llm
~~~

输出保存在 data/local/m5。服务只用规则。外部模型仅参与离线评测，无权选择工具。额外字段、非法枚举、负窗口和连接串均不能通过结构化解析。无效 JSON 计为错误，网络或鉴权失败则终止外部评测，不混入规则结果。

[实测摘要与错误样本](DBPilot-M5-results.json) 各意图 6 条测试问题，槽位全对率要求除意图外四个字段同时正确。P95 为串行单题耗时，包含外部网络等待。

| 方法 | Macro-F1 | 槽位全对率 | 结构合法率 | P95 | API token |
| --- | ---: | ---: | ---: | ---: | ---: |
| 规则 | 1.000 | 100% | 100% | 0.43 ms | 0 |
| deepseek-chat | 0.972 | 97.22% | 100% | 1363.53 ms | 8706 |

DeepSeek 把「Pod 崩溃」识别为 MySQL 故障，域外召回为 5/6，其他五类各 6/6。未核对账号结算单，成本按 API 返回的 token 计。种子和规则由同一开发过程产生，评测期间也做过回归修复，结果仅作覆盖性验证。当前规则在这些样本上没有显示出需要模型补足的差距，且本机只有 CPU 版 PyTorch，按方案未启动 QLoRA，未生成意图模型权重。后续应先用独立审核的真实脱敏问题重新评估。

## 回归、压测与录屏

在仓库目录按以下方式启动独立本地服务，压测脚本只请求本机 8765 端口。每次请求都会在本地 SQLite 写入合成会话。

~~~powershell
$env:DOMAIN="dbpilot"
$env:DBPILOT_LIVE="false"
$env:DBPILOT_BACKEND="offline"
$env:DATABASE_URL="sqlite+aiosqlite:///./data/local/m5-preview.db"
uv run --no-sync uvicorn app.asgi:app --host 127.0.0.1 --port 8765
~~~

另开 PowerShell 窗口运行以下命令。录屏需本机 Chrome，Playwright 仅用于演示。

~~~powershell
uv run --no-sync python -m scripts.dbpilot_load --requests 60 --concurrency 4
uv pip install --target data/local/browser playwright
$env:PYTHONPATH="data/local/browser"
uv run --no-sync python -m playwright install ffmpeg
uv run --no-sync python -m scripts.dbpilot_record
~~~

预热一次后，单进程、SQLite、内存检索、4 并发，40 条回放和 20 条拒绝共 60 条均符合预期。实测 47.75 请求/秒，端到端 P50 34.53 ms，P95 296.66 ms。该结果涵盖只读回放和拒绝，不代表 BGE 推理、真实数据库采样或生产吞吐量。实时鉴权与调用边界通过模拟探针测试，历史时间、错误别名、写操作和多指标请求均未触发探针。

脚本将演示录屏 DBPilot.webm 和截图 console.png 保存在 data/local/m5，并以 390 像素宽度检查指标查询与页面溢出。录屏和本地中间文件不进入 Git。
