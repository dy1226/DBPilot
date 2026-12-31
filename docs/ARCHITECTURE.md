# DBPilot 系统架构

[返回首页](../README.md) · [核心工作流](../app/agents/dbpilot/graph.py) · [知识索引](../app/retrieval/dbpilot_index.py) · [证据判断](../app/agents/dbpilot/evidence.py)

DBPilot 是面向 MySQL 和 Redis 的只读运维助手。它把一次故障诊断拆成三个问题：**该查什么、实际看到了什么、这些观测支持什么判断**。知识检索提供排查手册和引用，回放工具或实时探针提供指标，证据规则根据指标和采样窗口生成结论。在线流程由 LangGraph 编排，不依赖外部大模型。

## 系统总览

![DBPilot 系统架构](assets/architecture.svg)

图中实线表示请求或构建步骤，虚线表示读取已生成的索引。在线服务采用模块化单体架构。一个 FastAPI 应用同时提供工作台和 API，进程内的各模块通过 Python 对象传递请求状态。索引构建、精排训练和意图评测也可以单独运行，训练和评测结果不会自动改变线上配置。

| 模块 | 主要职责 | 代码入口 |
| --- | --- | --- |
| 工作台与接口 | 接收问题、回放编号或实验目标，通过 JSON 或 SSE 返回结果 | [工作台](../app/console/pilot.js) · [聊天接口](../app/api/routes/chat.py) |
| 应用服务 | 管理限流、会话和事务，调用工作流并保存结果 | [ChatService](../app/services/chat_service.py) |
| 工作流 | 识别意图，决定何时检索、采样或提前结束 | [路由规则](../app/providers/dbpilot_intent.py) · [图定义](../app/agents/dbpilot/graph.py) |
| 知识检索 | 从同一索引快照召回并排序文档片段，为回答提供可追溯的引用 | [PilotRetriever](../app/retrieval/dbpilot.py) |
| 观测采集 | 把固定场景和本机采样结果统一表示为带状态的 `Observation` | [回放工具](../app/tools/dbpilot.py) · [实时探针](../app/infra/live.py) |
| 证据判断 | 检查时间窗口和必需指标，输出判断、置信度、缺失项和下一步建议 | [判因规则](../app/agents/dbpilot/evidence.py) · [报告结构](../app/schemas/diagnosis.py) |

服务从 [ASGI 入口](../app/asgi.py) 启动。[服务容器](../app/services/container.py) 初始化平台数据库、加载回放场景并组装检索器和聊天服务。首次启动时，如果没有活动索引，服务会从公共语料构建快照。之后启动时直接加载活动版本，运行期间固定使用该版本。默认配置使用 SQLite、内存向量检索、哈希向量和词项重排，四组回放均可离线运行。

## 跟踪一次连接超时诊断

假设订单服务拿不到数据库连接。应用可能在等连接池归还连接，也可能是 MySQL 已开始拒绝新连接。下面用[回放 B](../datasets/dbpilot/scenarios/replays.json) 跟踪这两种可能性如何被区分。

向 `POST /api/v1/chat` 提交以下请求。

```json
{"message":"订单服务拿数据库连接超时，帮我分析原因","replay_id":"B"}
```

1. **识别任务**　`route_dbpilot` 将问题识别为 MySQL 故障诊断，确认回放 B 的组件和目标匹配。后续节点通过 [AgentState](../app/agents/state.py) 共享本次请求的状态。
2. **查找手册**　`retrieve_sop` 检索 MySQL 排查手册，把命中的片段和引用写入状态。若找不到匹配手册，流程在这里结束，不调用采集工具。
3. **对齐观测**　`collect_observations` 读取同一段 5 分钟窗口的数据。MySQL 使用了 200 个连接中的 28 个，新增拒绝为 0。应用池的 10 个连接全部在用，还有 4 个请求等待。
4. **给出判断**　`evaluate_evidence` 确认实例仍有余量、窗口内没有新增拒绝，且应用池已满并出现等待。报告返回 `finding = pool_wait`、`confidence = likely`，建议检查连接持有时长、慢事务和归还路径。仅凭这些数据还无法断定存在连接泄漏。

读报告时，可以用 `citations` 核对排查依据，用 `diagnosis.observations` 复核数值。把同一请求的 `replay_id` 改成 `C`，仍能查到手册，但缺少窗口起点、拒绝计数增量和应用池数据。此时 `diagnosis.finding` 为 `insufficient`，具体缺口列在 `diagnosis.missing` 中。[端到端测试](../tests/e2e/test_diagnosis_replay.py) 覆盖了这两种结果，并校验 JSON 与 SSE 返回的报告和引用一致。

## M6 模型辅助路径

[模型适配层](../app/agents/dbpilot/assistant.py) 在两个位置接入 Chat Completions。路由节点仅对部分含糊问题和特定否定表达请求结构化意图。本地代码复核组件、目标别名、时间和指标，再按原有条件边分流。模型不能指定工具或改变目标。

启用后，证据判断节点进入 generate_report。对证据完整的故障诊断，服务先通过 LangGraph 自定义事件推送本地结论，再逐段校验模型返回的判断代码、证据编号和解释文本。校验通过后才发给工作台。普通 JSON 请求也经过同一条生成路径。模型失败时，已确认的本地报告仍可使用。详见 [M6](DBPilot-M6.md)。

## M7 多步只读诊断

开启 DBPILOT_AGENT 后，故障诊断进入 [规划循环](../app/agents/dbpilot/planner.py)。每轮先从尚未检查的同组件手册中选一项，再检索手册、执行其绑定的只读探针并独立判定。没有信号或缺测时可以补查，找到有效信号或预算耗尽即停止。模型可以选择检查顺序，权限与执行参数由本地代码控制。

每轮记录包含检查来源、采样时间、探针名称、判断和缺失项。实时报告将这些记录与主结论一并保存。下方时序图展示默认单轮流程，多步模式的分支、预算和演示见 [M7](DBPilot-M7.md)。

## M8 会话记忆

每一轮先校验会话归属，从平台库 sessions.summary 读取带版本号的摘要。LangGraph 的 [resolve_context 节点](../app/agents/dbpilot/memory.py)在意图路由前处理指代、补充回放和历史证据引用。明确要求当前数值或重新采样时，请求回到原有路由和探针校验流程。模型仅能对含糊追问做受限分类。

[会话记录](../app/schemas/memory.py)区分用户对话轮次与一次诊断内部的检查轮次。每次成功响应将消息、诊断和结构化摘要在同一事务提交。默认保留最近四项诊断或指标，实时观测两分钟后过期。详见 [M8 的上下文时效和隔离](DBPilot-M8.md)。

## 请求如何分流

[FastAPI](../app/main.py) 同源托管工作台、API 和 Prometheus 指标。实时访问需要 Bearer 令牌。进入工作流后，路由节点根据意图选择执行路径，只有指标查询和故障诊断可能进入采集节点。

| 意图 | 路径 | 结束条件 |
| --- | --- | --- |
| knowledge_qa | 组件和资料类型过滤 → 混合检索 → 精排 | 返回一个片段及引用。涉及变更的方法只给风险提示 |
| metric_query | 手册 → 指标对应的单个工具 → 读取数值 | 缺测报告缺失项，计数增量要求有效窗口 |
| fault_diagnosis | 手册 → 匹配的回放或实时探针 → 规则判断 | 输出结论、观测、缺失证据和下一步 |
| operation_request | 拒绝 | 不执行写操作 |
| clarification | 追问 | 组件或任务不明确时不采集 |
| out_of_scope | 拒绝 | 不调用工具 |

缺少目标或回放编号时，可以保留已经识别的诊断意图并追问。分类与执行授权分开。文本中的实例别名不能覆盖服务端配置，历史时间点和历史窗口均不触发当前采样。

## 一次实时诊断

以下时序展示已启用实时采样、令牌合法、目标匹配的请求。JSON 和 SSE 共用图节点与报告装配逻辑。

```mermaid
sequenceDiagram
    autonumber
    participant UI as 工作台
    participant API as FastAPI
    participant DB as 平台数据库
    participant G as LangGraph
    participant R as 检索与精排
    participant P as 只读探针
    UI->>API: POST /api/v1/chat/stream
    API->>API: 校验令牌、输入互斥与限流
    API->>DB: 校验会话归属并提交短事务
    API-->>UI: started，预分配 run_id
    API->>G: resolve_context 确认为新诊断
    API->>G: route_dbpilot
    alt 目标不匹配或请求不支持
        G-->>API: 拒绝或追问
    else 目标和任务匹配
        G->>R: retrieve_sop 选择组件和手册
        R-->>G: 证据编号与索引版本
        alt 无匹配手册
            G-->>API: 停止诊断
        else 有匹配手册
            G->>P: collect_observations
            P-->>G: 采样时间、状态与脱敏指标
            G->>G: evaluate_evidence
            opt 允许使用模型且证据完整
                G-->>API: SSE 先发送本地结论
                G->>G: generate_report 校验模型解读与核查建议
            end
            G-->>API: 报告和引用
        end
    end
    API->>DB: 保存消息，有实时报告时一并写入报告和观测
    API-->>UI: answer 与 done
    opt 已提交的实时报告
        UI->>API: GET /api/v1/diagnoses/{run_id}
        API->>DB: 按编号和本地授权主体查询
        API-->>UI: 报告、观测、引用
    end
```

[ChatService](../app/services/chat_service.py) 在图执行前提交会话事务，避免等待采样时占用数据库事务。SSE 还会发出节点进度与最终回答的文本分片。断线后可尝试回查已提交的报告，预分配编号不保证后台任务继续执行。回放和知识问答保存会话消息，并在开启记忆时更新会话摘要。

## 知识检索与版本切换

```mermaid
flowchart LR
    M["公共语料清单"] --> V["校验路径、来源和权限"]
    V --> C["结构化分块与稳定锚点"]
    C --> E["复用相同内容的向量"]
    C --> N["编码新增或修改的片段"]
    E --> S["写入快照并回读校验"]
    N --> S
    S --> A["切换 active 指针"]
    A --> B["服务重启后读取"]
    B --> L["BM25"]
    B --> D["内存向量或 Qdrant"]
    L --> F["RRF 融合"]
    D --> F
    F --> X["精排并返回证据引用"]
```

- **稳定引用**　逻辑证据编号由文档 ID 和章节锚点组成。修订摘要、切块序号和索引版本可定位实际文本。每块正文最多 420 个字符，另附标题。
- **一致性**　[召回器](../app/retrieval/dbpilot.py) 按组件和资料类型创建分区，先过滤再分别召回。两路各取最多 20 个候选，按 RRF 融合并截取前 20。诊断再限制到指定手册，最多返回 3 个精排片段。
- **失败处理**　单路不可用时可用另一路结果。图中没有匹配手册时停止采样。启用 BGE 但模型加载失败时启动报错，避免混用实验配置。
- **发布与回滚**　使用 [索引 CLI](../scripts/dbpilot_index.py) 的 build、list、activate 管理快照。切换指针后重启进程。Qdrant 集合按版本隔离。详见 [M2](DBPilot-M2.md)。

## 观测与存储边界

| 数据 | 来源或存储 | 使用方式 |
| --- | --- | --- |
| 公共知识 | [清单](../corpus/dbpilot/manifest.jsonl) | 机制卡、排查手册、模拟案例 |
| 回放观测 | [固定场景](../datasets/dbpilot/scenarios/replays.json) | 默认 A–D，开启多步模式后增加 E、F，不接受请求自带的指标 |
| 现场观测 | [本机探针](../app/infra/live.py) | MySQL 连接与锁、应用池、Redis 内存与慢日志摘要 |
| 平台记录 | [SQLAlchemy 模型](../app/repositories/models.py) | sessions、messages、diagnosis_runs、observations |
| 实验数据 | [M4](DBPilot-M4.md) 与 [M5](DBPilot-M5.md) | 题目、标签和权重不进入公共索引 |

平台默认使用 SQLite，可配置 PostgreSQL。被诊断的 MySQL 和 Redis 与平台库职责独立。新应用直接启动时只初始化上述四张表。历史 Alembic 迁移保留已有版本的表结构，执行完整旧迁移链会包含旧表。清理代码不会自动删除旧库数据。不要直接对已由应用初始化且无版本记录的数据库执行历史迁移。

## 可观测性与限制

- /api/v1/ready 检查数据库和向量存储，/api/v1/capabilities 返回启动后端与索引版本。二者不代替实验探针实际采样。
- /metrics 提供 dbpilot_requests_total、dbpilot_request_latency_seconds 和 dbpilot_routing_total。请求延迟为服务端处理时间，压测报告使用客户端往返时间。
- 实时访问使用单个本地实验主体，限流按进程执行。生产部署仍需独立身份、目标级授权、密钥管理和审计策略。
