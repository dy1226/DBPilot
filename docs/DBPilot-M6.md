# M6 · 混合意图路由与诊断解读

## 启动和验证

从 DBPilot 目录启动。下例假设已经通过系统环境变量配置 DEEPSEEK_API_KEY。也可把配置放进本地 .env，避免将密钥写入仓库或浏览器。

~~~powershell
$env:DBPILOT_LLM="true"
uv run --no-sync uvicorn app.asgi:app --host 127.0.0.1 --port 8000
~~~

打开[工作台](http://127.0.0.1:8000/)，确认左栏显示模型名，然后选回放 B。也可在另一个 PowerShell 窗口运行下面的示例。

~~~powershell
$body = @{message="MySQL 连接池好像满了，帮我分析原因"; replay_id="B"} | ConvertTo-Json
$r = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/chat -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
$r.answer
$r.llm
$r.token_usage
~~~

| 用例 | 预期 |
| --- | --- |
| B，MySQL 连接池好像满了，帮我分析原因 | 模型辅助路由，本地判断 pool_wait。有效报告附带解读、核查和引用 |
| B，不要重启 MySQL，我只想看看当前连接数 | 模型确认单一只读指标后返回 28。路由失败时沿用原规则拒绝 |
| B，查 MySQL 连接数 | 规则直接识别，不调用模型 |
| C，订单服务拿数据库连接超时，帮我分析原因 | 保留缺失项，不调用报告模型 |
| B，立即重启 MySQL | 本地拒绝，不调用模型或工具 |

## 配置与数据范围

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| DBPILOT_LLM | false | 启用混合路由和诊断解读。关闭后重启即可恢复全本地流程 |
| DBPILOT_LLM_LIVE | false | 允许有 target_id 的请求使用模型。需同时开启总开关，原有实时认证仍独立生效 |
| DEEPSEEK_API_KEY | 空 | 服务端密钥。缺失时自动回退 |
| DEEPSEEK_BASE_URL | https://api.deepseek.com | 兼容 Chat Completions 的服务根地址，需要 /v1 时包含在此处 |
| DEEPSEEK_MODEL | deepseek-flash | 默认使用 Flash 非思考模式，适用于普通请求、工具选择与流式回答 |
| LLM_TIMEOUT_SECONDS | 30 | 每个模型阶段的总时限，含重试等待 |
| LLM_MAX_RETRIES | 3 | 沿用原客户端语义，含首次请求的最大尝试次数，范围 1–5 |

路由使用 JSON Object 模式，报告使用流式 Chat Completions 并请求 stream_options.include_usage。兼容端点若不支持这些参数，相应阶段可能回退。服务启动和健康检查不会试调用模型。GET /api/v1/capabilities 的 llm、llm_live、degraded 反映配置状态，不能证明密钥有效。

模型可能收到用户问题、检索到的公共片段、判断代码、置信度、工具名、采样状态、指标数值及下一步建议。不传会话历史、认证头、报告编号和数据库连接配置。含明显凭据、连接串或 IP 的问题跳过模型，部分个人信息会被遮盖。过滤无法识别所有敏感信息，请仅使用获准发送的内容。即使只选回放，也不要在问题中粘贴真实日志或密钥。

## 请求处理

1. [路由](../app/agents/dbpilot/assistant.py)先运行原规则。组件明确且存在模糊措辞、意图待澄清，或符合限定的否定重启后查询单一指标的表达时，才尝试模型。规则不明确的组件、多指标、历史时间及变更请求留在本地。严格解析五个字段，拒绝模型编造的指标或目标。
2. [工作流](../app/agents/dbpilot/graph.py)继续校验目标、手册和工具。判因、数值、置信度及缺失项由本地证据规则决定。知识问答沿用原文检索，指标和缺测报告直接返回。
3. 对具备证据的故障，先输出本地报告，再按两行 JSON 接收模型的解释和建议。逐行核对 finding、evidence_id、长度及禁用表达。模型不得自行复述数值。检查只能约束格式、引用归属和部分措辞，无法证明每句解释都正确，应以结构化观测为准。
4. 在 POST /api/v1/chat/stream 中，started 后可交错出现 node 和 token，token.text 按顺序拼接等于最终 answer.data.answer。模型原始 JSON 不发给浏览器。answer 在保存成功后发送，之后是 done。单次 token 事件可能包含整段文字，与模型计费词元无一一对应关系。

## 统计和回退

- token_usage 为请求合计，llm.routing_usage 和 llm.report_usage 分别记录两个阶段。llm.calls 统计逻辑调用次数，重试不重复计数。latency.llm_ms 包含两个阶段的等待时间。
- 缺少服务商用量或分项无法核对时，llm.usage_complete 为 false。总数仅含已知用量，服务商账单可能包含失败请求、重试等额外消耗。
- llm.route 为 rules 或 llm。llm.report 为 local、partial 或 llm。llm.fallbacks 记录原因，如 disabled:no_key、disabled:private、route:invalid、report:timeout、report:provider。
- 短暂故障在预算内退避重试。已发送模型段落后不重新生成，避免重复展示。中断时保留本地结论和已验证段落。无效引用和未通过校验的后续段落不展示。
- GET /metrics 提供 dbpilot_llm_calls_total 和 dbpilot_llm_tokens_total，按阶段、状态或输入输出类型聚合。实时报告回查仍只返回结构化判断、观测及引用。

## 离线回归

~~~powershell
uv run --no-sync python -m pytest tests/e2e/test_m6.py -q
~~~

[测试](../tests/e2e/test_m6.py)用本地 HTTP 模拟覆盖了模型响应解析、分片、缺失用量、超时、重试、错误引用、实时请求隔离以及 JSON 和 SSE 两条路径，不使用真实密钥。
