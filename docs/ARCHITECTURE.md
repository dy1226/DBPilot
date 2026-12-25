# DBPilot 系统架构

[返回首页](../README.md) · [核心工作流](../app/agents/dbpilot/graph.py) · [知识索引](../app/retrieval/dbpilot_index.py) · [证据判断](../app/agents/dbpilot/evidence.py)

![DBPilot 系统架构](assets/architecture.svg)

实线表示请求或构建步骤，虚线表示使用已生成的索引。在线服务启动时固定一个快照。精排训练和意图模型评测各自独立运行，实验结果不会自动改变线上配置。

## 请求如何分流

[FastAPI](../app/main.py) 同源托管工作台、API 和 Prometheus 指标。[服务容器](../app/services/container.py) 组装数据库、索引、精排器、回放工具和 LangGraph。工作台只提交文本、回放编号或实验目标，实时访问还需 Bearer 令牌。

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

[ChatService](../app/services/chat_service.py) 在图执行前提交会话事务，避免等待采样时占用数据库事务。SSE 还会发出节点进度与最终回答的文本分片。断线后可尝试回查已提交的报告，预分配编号不保证后台任务继续执行。回放和知识问答只保存会话消息。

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
| 回放观测 | [固定场景](../datasets/dbpilot/scenarios/replays.json) | 只允许 A–D，不接受请求自带的指标 |
| 现场观测 | [本机探针](../app/infra/live.py) | MySQL 连接与锁、应用池、Redis 内存与慢日志摘要 |
| 平台记录 | [SQLAlchemy 模型](../app/repositories/models.py) | sessions、messages、diagnosis_runs、observations |
| 实验数据 | [M4](DBPilot-M4.md) 与 [M5](DBPilot-M5.md) | 题目、标签和权重不进入公共索引 |

平台默认使用 SQLite，可配置 PostgreSQL。被诊断的 MySQL 和 Redis 与平台库职责独立。新应用直接启动时只初始化上述四张表。历史 Alembic 迁移保留已有版本的表结构，执行完整旧迁移链会包含旧表。清理代码不会自动删除旧库数据。不要直接对已由应用初始化且无版本记录的数据库执行历史迁移。

## 可观测性与限制

- /api/v1/ready 检查数据库和向量存储，/api/v1/capabilities 返回启动后端与索引版本。二者不代替实验探针实际采样。
- /metrics 提供 dbpilot_requests_total、dbpilot_request_latency_seconds 和 dbpilot_routing_total。请求延迟为服务端处理时间，压测报告使用客户端往返时间。
- 实时访问使用单个本地实验主体，限流按进程执行。生产部署仍需独立身份、目标级授权、密钥管理和审计策略。
