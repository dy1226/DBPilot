# M7 · 多步只读诊断

当第一项检查没有捕获异常时，DBPilot 可以继续查看同一组件的其他信号。每轮由服务端控制可选手册和探针，模型只选择下一项检查。未启用模型时，工作流按本地优先级运行。

## 在本机演示

在项目根目录打开 PowerShell。启用模型时沿用 [M6 的环境变量](DBPilot-M6.md)，需要支持 Chat Completions 工具调用的端点。模型调用会产生用量。将 DBPILOT_LLM 设为 false 即可离线体验两组回放。

~~~powershell
$env:DBPILOT_AGENT="true"
$env:DBPILOT_LLM="true"
uv run --no-sync uvicorn app.asgi:app --host 127.0.0.1 --port 8000
~~~

打开[工作台](http://127.0.0.1:8000/)，选择 E 或 F，点击「开始分析」。点击报告中每一轮的标题可查看对应探针和时间。GET /api/v1/capabilities 中 agent 表示多步开关，llm 表示模型配置，两者独立。

| 回放 | 第一轮 | 第二轮 | 结论边界 |
| --- | --- | --- | --- |
| E，MySQL 连接超时 | 实例 28/200，应用池 4/10，无新增拒绝或排队 | 12 条锁等待关系，2 个阻塞事务 | 当前发现锁等待，无法仅凭它认定死锁或确认超时根因 |
| F，Redis 命中率下降且变慢 | 没有观察到新增淘汰或自然过期 | 3 条慢日志，最长 82,000 微秒 | 需核对记录时间、客户端延迟和请求分布 |

表中顺序对应默认问题和本地规则。模型可以先检查其他相关信号，发现明确观测后提前停止。回放为固定的模拟样本。A–D 仍只提供各自已有的数据。关闭多步模式后 E、F 不会触发采集。

## 从选择到停止

~~~mermaid
flowchart TD
  R[route_dbpilot] -->|多步故障诊断| P[plan_check]
  P -->|手册允许且预算充足| C[run_check]
  C --> S[检索本轮 SOP]
  S -->|缺失| F[finish_checks]
  S -->|找到| O[调用同组只读探针]
  O --> V[本地证据判断]
  V -->|更新观测和已查项目| P
  P -->|有信号、无候选或预算已满| F
  F -->|有完整证据且启用模型| G[generate_report]
  F -->|其他情况| A[本地答复]
~~~

- **选项从哪里来**　[路由节点](../app/agents/dbpilot/graph.py)确认组件、目标、采样与回放互斥条件。[规划器](../app/agents/dbpilot/planner.py)根据症状和实际可用数据构建候选集，移除已检查项。指标查询、知识问答、拒绝和追问不进入循环。
- **工具如何选**　首轮只有一项时直接执行。存在选择时向模型提交问题、已有的观测摘要、判定代码和缺失项。每轮只接受一个名称匹配的函数调用，参数必须是空对象。第二轮可选 finish。模型返回重复函数、跨组件函数、任意参数或服务错误时，当前轮降级到规则，本次后续规划也使用规则。
- **执行范围**　mysql_connections 同时采集 MySQL 连接和应用连接池，计为两个探针。mysql_locks、redis_memory、redis_latency 各计一个。当前每个组件只有两组检查，最多运行两轮。模型无法传递连接地址、凭据、SQL 或其他命令。每轮都需要检索到对应手册。
- **时间窗口**　同一轮的探针在同一观测区间采集。不同轮次独立判定，各自保留起止时间。最终报告的时间对应主判断所在轮次。可在每轮记录中核对时间，避免把前后两个快照当作同时发生。
- **停止条件**　发现有效信号时停止。缺测或没有信号时，才考虑补查。停止原因包括 evidence、exhausted、model_stop、round_limit、tool_limit、timeout 和 no_sop。首轮没有完成时只返回提示，后续中止时保留已完成的证据。出现锁等待、慢日志只能说明观察到了相应现象。
- **对外数据**　继续沿用 M6 的敏感内容检查。实时请求默认仅在本机规划，只有额外启用 DBPILOT_LLM_LIVE 并通过原有实时鉴权才允许模型参与。不要在问题中写入敏感信息。

## 预算和用量

| 环境变量 | 默认值 | 含义 |
| --- | --- | --- |
| DBPILOT_AGENT | false | 开启多步诊断及 E、F 回放 |
| DBPILOT_AGENT_MAX_ROUNDS | 5 | 检查轮数上限，最多 5，受可用手册数限制 |
| DBPILOT_AGENT_MAX_TOOLS | 8 | 探针调用预算，最多 8。优先组预算不足时不拆开执行 |
| DBPILOT_AGENT_MAX_PLANS | 2 | 模型规划次数上限，设为 0 切换本地规则规划 |
| DBPILOT_AGENT_TIMEOUT | 60 | 秒，从进入诊断循环起计，限制规划、检索、采样与后续报告生成。不含前置路由和持久化 |

规划次数是逻辑调用次数，网络重试沿用 M6 的限制。路由和报告生成另外计数。规划预算耗尽后仍可按规则完成预算内的检查。

JSON 和 SSE 最终响应均包含 llm.planning_usage。token_usage 包括路由、各轮规划与报告用量。Prometheus 模型指标中 stage 为 plan。诊断完成后，diagnosis.agent 包含 steps、tool_calls、plans、stop。实时记录沿用原有实验令牌回查。SSE 的 plan_check 节点可携带 round、guide、selected_by，run_check 携带 check。仅展示动作和确定性观测摘要。

## 验证

~~~powershell
uv run --no-sync python -m pytest tests/e2e/test_m7.py -q
~~~

[测试](../tests/e2e/test_m7.py)使用模拟模型接口和本地回放，涵盖下一轮反馈、提前停止、工具白名单、非空参数、重复调用、预算限制、缺失手册、实时隔离与回查。真实模型的判断顺序和 Token 消耗会随输入、端点和模型版本变化。
