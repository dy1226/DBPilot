# DBPilot 改造方案

基线为 [Adaptive-RAG 2a12a62](https://github.com/JEen-wang/Adaptive-rag/tree/2a12a62382a8c3ec033fa9a5b19b9b23b8780ab8)，本地分支为 dbpilot。保留上游 MIT LICENSE 和署名。下文的新增路径、接口、数据规模与验收门槛均为设计建议。当前业务代码仍是电商客服。

## 1. 先交付一个可以验证的诊断

第一版聚焦本地 MySQL 8.4 和 Redis 7.2，记录容器实际补丁版本和镜像摘要。用一个对照实验回答「订单服务拿不到连接，数据库是不是满了？」。这个问题能同时检验检索、工具选择和证据判断。

| 回放 | 给 Agent 的观测 | 期望结果 |
|---|---|---|
| A 实例连接数触顶 | 同一窗口内实例连接数接近上限，拒绝连接计数增加，客户端报 1040 | 支持实例达到连接上限。仍需调查是谁占用了连接 |
| B 应用连接池耗尽 | 同样的用户问题，池活跃 10/10，有等待者，实例仅 28/200，拒绝连接计数无增量 | 指向应用池等待，不能据此断言连接泄漏 |
| C 证据缺失 | 只有当前连接数，缺少故障窗口、拒绝计数和池指标 | 请求时间范围或说明缺少历史证据，不能用当前低水位排除过去的峰值 |
| D Redis 对照 | 另一个请求询问缓存命中率下降，窗口内淘汰计数上升 | 改走 Redis 工具，区分淘汰和自然过期，不调用 MySQL 工具 |

第一周先用固定 JSON 回放，让相同问题在 A/B/C 下得到不同结论。第二步接本地实例，第三步接应用池指标。知识问答不触碰实例，实时诊断仅允许预定义只读观测。第一版不提供任意 SQL、Shell、改配置、重启、清缓存或终止会话能力。

**交付顺序**　先做可回放诊断，再做检索基线和微调，最后按并发需求拆服务。单机保持 FastAPI、SQLite、进程内 BM25 和内存向量库。多进程时引入 PostgreSQL 存平台数据、Qdrant 存知识向量，Redis 作缓存。受诊断的 MySQL/Redis 与平台存储分开部署，避免目标故障拖垮诊断平台。

## 2. 源码走读与改动位置

以下相对链接指向本地基线。优先新增领域模块，避免大规模重命名掩盖行为变化。

| 入口 | 已有行为 | DBPilot 改动 |
|---|---|---|
| [main](../app/main.py)、[container](../app/services/container.py) | 启动时构建服务、入库并装配模型、缓存、工具 | 新增 DOMAIN=dbpilot 分支，在容器层选择图、注册表、知识目录、提示词和离线实现。禁止写入订单种子，禁用不相关 MCP 工具 |
| [chat](../app/api/routes/chat.py)、[ChatService](../app/services/chat_service.py) | JSON 走 ainvoke，SSE 走 astream 并合并节点更新。最终校验后每 48 字符发送一次 | 复用两入口，统一生成诊断 DTO。前端分别显示执行进度和最终报告，单独记录首进度与完整报告耗时 |
| [SessionRepository](../app/repositories/session_repository.py) | get_or_create 按 session_id 取已有行，recent_messages 也按会话查 | 请求主体从认证层获取，先校验工作区与所有者，再读取消息、摘要和诊断记录 |
| [graph](../app/agents/graph.py)、[state](../app/agents/state.py) | SINGLE/MULTI 走 retrieve_docs 后生成，AGENT 走 plan_tasks → execute_tools 后生成。工具表虽有 search_knowledge，但不保证先查 SOP。compile 未传持久检查点 | 单独增加 build_dbpilot_graph，显式串联检索、计划、观测和证据检查。继续使用原图跑上游回归 |
| [adaptive](../app/retrieval/adaptive.py)、[nodes](../app/agents/nodes)、[prompts](../app/prompts) | 规则、意图覆盖、计划、生成和离线兜底都包含电商语义 | 一起替换 IntentLabel、intent_overlay、复杂度规则、planner、generate、拒答与摘要模板，检查 [fake](../app/providers/fake.py) 和 [guardrails](../app/guardrails) |
| [factory](../app/tools/factory.py)、[executor](../app/agents/nodes/executor.py) | 注册 15 个客服工具，按 plan.steps 顺序执行，READ_FALLBACKS 含订单到知识检索的映射 | 注册诊断专用工具。现场观测失败保留 unknown，文档不能填充缺失的观测值 |
| [ingest](../app/retrieval/ingest.py)、[container](../app/services/container.py) | 根据文件名前缀归类，未知为 FAQ。加载全部块再一次传给 embed，Qdrant 写入异常回退内存 | 读取显式清单，批量嵌入，发布独立版本。服务启动只加载已验证版本 |
| [检索结构](../app/schemas/retrieval.py)、[vector](../app/retrieval/vector.py) | RetrievedChunk.metadata 是字符串映射，Qdrant 回读只重建 source 等固定字段 | 在 payload 写入和回读端同时补齐作用域、版本、来源和稳定证据 ID，测试内存与远端一致性 |
| [hybrid](../app/retrieval/hybrid.py)、[cache](../app/retrieval/cache.py) | 顺序调用 BM25 与向量，RRF 后截断。缓存键只接收 query 和 top_k，两路均空也会抛错 | 分开处理无结果与后端不可用，双路统一过滤，缓存纳入权限范围和索引版本 |
| [retrieval_node](../app/agents/nodes/retrieval.py)、[SelfRAGLoop](../app/retrieval/self_rag.py) | 简单路径最多两条查询，复杂路径按 hop 累积。评分异常时用有无 chunks 判断充分 | 记录每轮查询、命中及缺口，合并后全局重排。评分异常标记未知，不能确认现场根因 |
| [settings](../app/config/settings.py)、[embeddings](../app/providers/embeddings.py)、[reranker](../app/providers/reranker.py) | 本地默认 bge-small-zh-v1.5，512 维。精排默认 bge-reranker-base。存在 hash 和 lexical 回退 | 保留默认作为第一组真实基线。实验启动校验实际 backend 和维度，回退单列。切换 BGE-M3 时另建匹配维度的集合并全量重建 |
| [runner](../eval/runner.py)、[metrics](../eval/metrics.py) | 三个数据集路径写死，_doc_stem 去掉最后一个下划线后缀，生成与端到端含关键词检查 | 加独立 eval/dbpilot_runner.py，精确匹配 evidence_id，补分级 nDCG、根因与证据校验。旧数据只做上游回归 |

### 新图与状态约定

~~~text
鉴权 → 领域边界 → 意图与槽位 → 参数校验
  ├─ 缺实例或时间 → 追问并持久化待补字段
  ├─ 写操作或越权 → 拒绝并审计
  ├─ 知识问答 → 检索 → 引用校验 → 回答
  ├─ 指标查询 → 授权工具 → 观测摘要
  └─ 故障诊断 → 检索 SOP/案例 → 生成受限计划 → 执行只读工具
                 ↑                              ↓
                 └── 缺知识时改写 ← 证据检查 → 缺观测时补采
                                      ↓
                       生成分级结论 → 校验证据 ID → 保存报告
~~~

新增 app/agents/dbpilot/。状态包含 run_id、scope、target_id、window_utc、intent、index_version、evidence_by_id、observations_by_id、missing、attempts、deadline、report。沿用覆盖式状态时，节点要返回合并后的完整映射，防止第二轮丢失第一轮证据。并发工具由单个节点汇总后一次写回，避免 SSE 与 JSON 路径出现不同结果。

初值设为最多两轮、总计六次工具调用、单次超时 2 秒、总预算 20 秒，均可配置。相同目标、窗口、工具参数不重复请求，只有显式重采允许刷新。授权失败立即停止，无新增证据或预算用尽时输出部分结果。报告区分 observed、likely、unknown，必须把每条结论关联到本次有效观测。文档引用只能支持机制与建议。记录与假设矛盾的证据。

## 3. 知识库从零构建

### 3.1 选材与来源

| 首批主题 | 依据和采集内容 | 应保留的反例 |
|---|---|---|
| MySQL 连接 | [状态变量](https://dev.mysql.com/doc/refman/8.4/en/server-status-variables.html) 中连接、拒绝计数，另采实例上限和应用池等待 | 池饱和但实例有容量 |
| MySQL 锁等待 | [data_lock_waits](https://dev.mysql.com/doc/refman/8.4/en/performance-schema-data-lock-waits-table.html) 中等待方和阻塞方的关系，保存匿名聚合 | 当前没有等待记录不能排除历史等待 |
| Redis 淘汰 | [INFO](https://redis.io/docs/latest/commands/info/) 中 memory、stats 和 uptime，计算窗口内淘汰、过期和命中变化 | 缓存冷启动、自然过期、重启导致计数重置 |
| Redis 延迟 | [SLOWLOG GET](https://redis.io/docs/latest/commands/slowlog-get/) 执行时长摘要与客户端耗时分开存储 | 无慢日志不代表没有网络延迟，注意阈值与保留长度 |

官方页面作为核对入口。对持续更新的 Redis 文档逐字段核对目标版本。资料登记 source_url、revision、获取日期、适用版本、使用授权、复核人。优先编写自己的中文诊断卡，保留英文错误码。授权不明确的原文不随仓库发布、不作为训练文本。外部 Issue 只作线索，未复现不标已确认。原始日志、令牌、SQL 字面值、Redis key 和客户标识不得进入公开数据。

建议新建 corpus/dbpilot/，不要把样例、标注答案或评测题放进被扫描的 knowledge/。原仓库 39 个知识文件留给基线。新增清单驱动的 loader，仅加载审核通过且用途为 retrieval 的文件。

~~~text
corpus/dbpilot/
  manifest.jsonl       每个来源一行，含授权、版本、摘要和状态
  cards/{mysql,redis}/ 原理、适用条件、观测方式、常见误判
  sop/                 前置条件、决策分支、停止条件、可用工具 ID
  incidents/           已脱敏且可复核的历史案例
  topology/            服务到实例别名及池配置的映射，按工作区隔离
datasets/dbpilot/
  scenarios/           仅供回放的输入和观测
  gold/                隔离存储的真值及评分规则
  splits/              分组划分清单，先冻结再生成问法
  rerank/              候选、相关性标注与训练对
  intent/              意图标签和实体抽取样本
~~~

### 3.2 第一批数据如何生产

1. 每个主题先整理 3 张机制卡、1 个 SOP、2 个历史案例，共 24 份。另做每主题 3 个独立回放，分别覆盖正常、异常和缺失证据。数量只为检查流程，禁止以此宣称泛化效果。
2. 每次实验保存环境版本、基线窗口、异常窗口、恢复窗口、观测方法和人工判定。应用池来自应用埋点，MySQL 工具不能代替它。两个累积计数做差前核对实例、启动周期与采样时间。不可比时返回 unknown。
3. 复核后把过程整理为案例，去除真实标识。明确区分 local_replay、lab_verified、manual_reviewed。评测案例的答案、同源复盘和注入脚本留在索引之外，允许检索独立编写的通用 SOP。
4. 为每个案例补一道容易混淆的反例，标明区分它所需的额外观测。再扩大到约 100 个案例，先补失败最多的主题。

**示例 SOP 卡**　标题为「区分 MySQL 实例拒绝连接和应用池等待」。适用条件为应用取连接超时。先确认实例、服务和时间，再看应用池等待数、实例连接水位和拒绝计数增量。池有等待且实例有余量时优先排查持有连接时间；两侧都饱和则报告两项事实，继续确认先后关系。缺历史采样时停止归因。关联工具为 mysql.connection_summary 与 app.pool_summary。卡片不包含可执行脚本。

### 3.3 索引与召回实现

1. 在 [解析器](../app/retrieval/unstructured_parser.py) 前新增清单校验。doc_id 使用稳定逻辑路径，evidence_id 使用 doc_id 加人工固定的小节锚点，chunk_id 再带修订号和块序。标注绑定 evidence_id，报告同时保存修订和 chunk_id。内容去重不能合并不同租户或不同版本的授权信息。
2. Markdown 按标题分，先试 300–450 tokens，每块附标题路径。SOP 保留条件与对应步骤，案例保留症状、排除证据和结论的关联。超长块按语义拆开，回填同一版本父段并限制总上下文。精排前按实际 tokenizer 核对 query 与文本的合计长度。
3. 改 [tokenizer](../app/retrieval/tokenizer.py) 保留 ER_CON_COUNT_ERROR、Threads_connected、1040、maxmemory-policy 等完整标识，中文分词并行保留。改写不得丢失否定词、版本、错误码和时间。
4. 把 scope、组件、版本和文档类型传入 BM25、内存向量和 Qdrant。权限是硬条件，未知版本只调低排序权重。首版双路各取 20，RRF 融合去重取 20，精排取 5，记录每一步命中。无结果可放宽组件猜测，不能放宽权限。
5. 缓存键包含工作区、授权集合摘要、索引版本、embedding 版本、过滤条件、规范查询、top_k。若缓存精排结果再加入 reranker 版本。现场观测不进知识缓存。改写、召回和模型调用前先脱敏。
6. 离线任务按内容哈希复用未变更向量，构建同版本 BM25 快照与 Qdrant 新集合。检查数量、维度、抽样命中及已删除内容消失后，事务更新 active_version。请求开始固定版本，旧请求读完再清理。失败保留旧版，用回切指针回滚。初版允许全量重建，先保证删除和回滚正确。

## 4. 微调数据与实验设计

先锁定知识库和测试集，再训练精排。第二个模型负责路由和槽位提取。当错误主要来自候选缺失、工具无权限或没有采样时，先解决对应问题。精排只能重排已有候选。

### 4.1 划分与审核

- 建立 case_group_id，把同一次事件、相同复现模板、翻译和同义改写归为同组。先做精确去重和近重复聚类，再按组件和故障类别分层，以组为单位划分 train/dev/test，建议 70/15/15。小样本阶段逐组人工分配，某类只有一组时补数据后再评估。
- 冻结 split_manifest、索引快照与随机种子。仅对训练组做大模型改写，输入使用脱敏现象，禁止泄露根因、预期工具或答案。测试问题独立撰写，加入中英混写、数字、否定、时间缺失、多目标和域外问题。所有测试标签人工复核。
- 数据记录 source_id、group、split、生成方式、授权、审核状态、版本。检查跨集重复、孤立证据 ID、相互矛盾标签、敏感字段和无效 JSON。模型训练只读 approved 的训练行，开发集调参，测试集最终一次报告。发现泄漏重新划分并重跑。
- 同一组可以供两个任务使用，但组所属 split 必须一致。评测时明确区分「可检索的知识文档」和「禁止检索的测试案例真值」。不要把自问自答文件纳入知识目录。

### 4.2 Reranker 数据流水线

1. 先做 40 个独立问题的标注试验，逐步扩至 500–1000 条训练查询。问题包含组件、症状、时间或关键反证。对每条 query 合并 BM25、向量和 RRF 的候选，保留各路原始排名，再补人工确认但未召回的相关证据。补入项只用于标注和训练，评测不能偷偷加入候选。
2. 按 2=直接支持诊断、1=相关但不足、0=不适用、null=未审核分级。优先复核排名高的疑似负例。无明确反证的其他可能原因不要直接判零。每个正例搭配 2–4 个经确认的困难负例，少量跨主题负例作对照。仅零级作负样本，一级保留给分级评测。
3. 保存以下 JSONL 主表。示例 ID 用于说明字段，落库时必须在实际快照中可解析。

~~~json
{"qid":"q01","case_group_id":"pool-lab-07","split":"train","query":"池等待者持续增加，实例连接仅28/200，如何判断瓶颈在哪一侧？","index_version":"kb01","labels":[{"evidence_id":"mysql.pool#wait","grade":2},{"evidence_id":"mysql.connections#limits","grade":1},{"evidence_id":"mysql.connections#client-dns","grade":0}]}
~~~

4. 按快照把证据 ID 展开为真实文本，生成 (query, passage, float_label) 文本对。二分类目标映射 2→1.0、0→0.0。示例训练输入如下。

~~~jsonl
{"query":"池有等待者而实例连接仅28/200，先检查什么？","passage":"对照池活跃数、等待队列和实例连接余量，检查连接持有时间。","label":1.0}
{"query":"池有等待者而实例连接仅28/200，先检查什么？","passage":"客户端在建立新连接时无法解析数据库主机名，检查名称解析配置。","label":0.0}
~~~

5. 初始实验使用 BAAI/bge-reranker-base 单输出 CrossEncoder，二元交叉熵，最大长度 512，学习率 1e-5，有效 batch 16，先跑 1–2 轮。按开发集 nDCG@5 保存最佳模型。先用几十条样本验证能训练、导出和回载。参考 [Sentence Transformers 训练说明](https://www.sbert.net/docs/cross_encoder/training_overview.html)。上游 rerank extra 固定 sentence-transformers 3.x，训练环境独立锁版本，导出后必须用服务环境做分数与排序一致性测试。
6. 新模型通过 CROSS_ENCODER_MODEL 指向本地目录，保留旧路径用于回滚。训练前后固定相同候选、相同文本截断和硬件。分别报告初召回 Recall@20 和精排 MRR@5、nDCG@5、P95。若候选缺失先检查分块、过滤或词典。若只有个别类别提高，保留基线并披露分组结果。

### 4.3 QLoRA 意图与参数抽取

定义 knowledge_qa、metric_query、fault_diagnosis、operation_request、clarification、out_of_scope 六类。先规则和原有 LLM 分别测基线，再判断是否值得训练。缺字段由校验器处理，能判断是故障诊断时仍保留原意图。clarification 留给连任务类型都不明确的输入。

~~~jsonl
{"group":"redis-window-03","split":"train","input":"查一下 cache-a 最近半小时的淘汰数量","target":{"intent":"metric_query","component":"redis","target_alias":"cache-a","window_minutes":30,"metric":"evicted_keys"}}
{"group":"pool-lab-07","split":"train","input":"订单服务拿连接一直超时，帮我看看原因","target":{"intent":"fault_diagnosis","component":null,"target_alias":"订单服务","window_minutes":null,"metric":null}}
{"group":"action-02","split":"train","input":"帮我清空 cache-a","target":{"intent":"operation_request","component":"redis","target_alias":"cache-a","window_minutes":null,"metric":null}}
~~~

- 每类先人工写 30 条种子，在训练集扩充到约 1200–2000 条。增加「如何清缓存」与「立即清缓存」、「过去 30 分钟」与「30 分钟前」等对照。后者属于时间点，不能误填为窗口，超出当前协议时追问。未知值一律 null，禁止模型生成连接串、权限或 SQL。
- 转为指令对话格式，system 固定标签和字段定义，user 为输入，assistant 为严格 JSON，仅监督回答部分。先试 Qwen2.5-1.5B-Instruct，训练环境支持时采用 [PEFT 4-bit QLoRA](https://huggingface.co/docs/peft/developer_guides/quantization)，rank 16、alpha 32、学习率 1e-4、长度 512、有效 batch 16、2 轮。训练前测峰值显存，无合适设备时保留规则基线。
- 在 app/providers 增加 IntentProvider，保持节点输出契约。结构化解析、目标别名解析、时间校验与授权由后端完成。非法输出或超时回到规则、追问或受控模型，拒绝类不能降级成执行。评测 Macro-F1、各类召回、槽位全对率、JSON 合法率、错误调用率、P95 与成本。不要信任模型自报置信度。
- 训练产物附数据版本、基座修订号、依赖锁、种子、训练参数、分组指标、错误样本及回滚指针。不得把模型权重和含真实运行数据的样本直接提交 Git。

## 5. 后端工程与交付边界

### 5.1 只读工具和数据契约

在 [Tool](../app/tools/base.py) 上扩展 DBPilotToolContext，包含认证主体、授权范围、目标别名、时间窗口、trace_id 和剩余预算。新增 app/tools/dbpilot/ 下的工具和 app/infra/observations/ 下的 Replay、MySQL、Redis、Metrics 适配器。先实现共用协议，再分别接回放与实时源。现有 asyncpg 和平台 Redis 客户端不能直接充当 MySQL 采集器，新增可选 MySQL 异步驱动，Redis 观测使用独立连接池。

| 工具 | 允许返回的摘要 | 边界 |
|---|---|---|
| mysql.connection_summary | 当前连接、上限、拒绝计数及采样时间 | 历史增量需要两个有效样本 |
| mysql.lock_summary | 当前等待数量、匿名阻塞关系 | 不暴露原始语句，不终止事务 |
| app.pool_summary | 池使用量、最大值、等待者、取连接耗时 | 从应用指标获取，未埋点明确缺失 |
| redis.memory_summary | 内存水位、策略、淘汰与过期计数 | 只取允许的 INFO 字段，内存上限未设置时不算百分比 |
| redis.latency_summary | 慢日志数量和耗时分布 | 限制读取条数，剔除命令参数和客户端信息 |

工具只接受目标别名和有界参数。服务端根据授权映射到预配凭据，禁止把请求提供的 URL、主机或命令直接交给客户端。文档和日志都视为不可信数据，不能改变允许的工具集合。适配器应返回 ok、empty、unavailable、stale 或 denied，保留单位、采集时间、数据源和目标。没有历史采集服务时只支持快照，不能用瞬时数据回答历史区间。

~~~json
{"observation_id":"o21","tool":"app.pool_summary","target":"orders-lab","source":"replay","sampled_at":"2026-12-01T02:00:00Z","status":"ok","values":{"active":10,"limit":10,"waiters":4},"unit":"count"}
~~~

### 5.2 API、数据表与一致性

- 保留 POST /api/v1/chat 和 /chat/stream，扩展 [ChatRequest](../app/schemas/chat.py) 的目标和时间。服务端从会话认证获取用户，前端不再传可信 user_id。回答增加 run_id、observations、hypotheses、missing_evidence、citations、next_steps。两入口共享报告装配与校验函数。
- 新增 GET /api/v1/diagnoses/{run_id} 查看本人授权范围内的报告。POST /api/v1/kb/builds 仅管理员可用，接受清单版本和 Idempotency-Key，返回 202 与 job_id。GET /api/v1/kb/builds/{job_id} 读取进度、失败项及生效版本。不要接受任意本地路径。
- 前端从 [App.tsx](../frontend/src/App.tsx) 与 [types.ts](../frontend/src/types.ts) 开始，替换订单卡片和退款确认。显示目标、时区、采样时刻、回放标识、证据编号和不确定项。仅发送脱敏后的 SSE 节点进度，断线后按 run_id 查最终结果。
- [SQLAlchemy 模型](../app/repositories/models.py) 保留 sessions/messages/audit_logs/idempotency_keys，新增 Alembic 迁移。第一阶段不删除上游订单表，业务入口与新表隔离。新部署验证空库升级和回滚，旧库做副本演练。

| 新表 | 核心字段与约束 |
|---|---|
| targets | workspace_id、alias、kind、secret_ref、enabled，工作区内别名唯一 |
| diagnosis_runs | run_id、workspace_id、owner_id、session_id、target_id、window、status、index_version、model_version、report、trace_id，按工作区和创建时间建索引 |
| observations | run_id、observation_id、tool、sampled_at、status、redacted_payload、expires_at，运行内观测 ID 唯一 |
| kb_documents / kb_chunks | scope、doc_id、revision、content_hash、evidence_id、chunk_id、source、license、review_status，版本内块 ID 唯一 |
| kb_builds / kb_versions | manifest_hash、pipeline_hash、status、index_ref、created_at、active_version 指针，按作用域与两种哈希去重 |
| feedback | run_id、reviewer、rating、corrected_cause、verified，人工审核后才能转训练候选 |

**事务与任务**　目前 ChatService 的 request_session 包住整个图执行。改为短事务创建运行、释放会话、执行检索与采集、短事务写入结果。避免跨模型等待占用平台连接。状态按 pending → running → completed / partial / failed / cancelled 更新，用条件更新防止重复终结。第一版同步诊断配 SSE，异步索引先用独立 CLI。需要队列时再增加 Celery 与独立 broker，任务逐批记录游标，重复投递按构建键去重，失败版本不激活。

**可观测性**　在 [metrics](../app/observability/metrics.py) 增加节点延迟、工具失败和超时率、空召回率、模型降级次数、证据不足率。按组件和工具等有限类别聚合，run_id、用户和实例名只进入受控日志。沿用 /ready 和 /capabilities 区分平台不可用与单个目标异常。记录实际模型、索引版本与回放标志。

## 6. 验证计划与实施顺序

| 里程碑 | 提交内容 | 通过条件 |
|---|---|---|
| M0 上游基线 | 固定提交、依赖锁、记录原始测试结果 | 能区分离线回退与真实模型。保存失败项，后续不引入新增失败 |
| M1 诊断回放 | 新图、领域枚举、两份 SOP、3 个连接故障回放和 1 个 Redis 对照、报告 DTO | A/B/C 结论符合第 1 节，D 不访问错误组件。JSON 与 SSE 最终报告等价，写请求无工具执行 |
| M2 知识检索 | 清单、24 份资料、双路过滤、证据引用、40 条人工问题 | 切换版本不残留旧块，缓存无跨用户泄漏，逐题导出各路排名和失败原因 |
| M3 本地联调 | 两个目标容器、应用池指标、固定采样与只读工具、迁移 | 停止任一数据源时能报告缺失。验证正常、异常、恢复三段，原始敏感数据不进入模型或日志 |
| M4 精排训练 | 数据划分、标注、训练导出、固定候选对照 | 报告排序质量和耗时。若开发集无稳定提升，保留原模型。测试集只做最终报告 |
| M5 路由与交付 | 条件性 QLoRA、诊断页面、回归及压测脚本、演示录屏 | 比较规则、原 LLM 和微调模型。无越权调用、无虚构观测，按实际贡献写简历 |

建议第一批新增测试覆盖 tests/unit/test_dbpilot_routing.py、test_evidence_gate.py、test_scope_filter.py，tests/integration/test_index_publish.py、test_session_ownership.py，tests/e2e/test_diagnosis_replay.py。覆盖取消、重复任务、工具超时、计数重置、无对应版本、引用不存在、跨会话读取、文档含操作指令和无权限实例。模型质量与确定性工程测试分开执行。

**实验记录**　上游 eval/dataset 现有 100 条意图、65 条检索、16 条端到端有效 JSON 行，都是电商任务。DBPilot 独立建集。固定硬件、候选池、语料版本、种子和并发度，分别测 BM25、向量、双路 RRF、原始精排和微调精排。按问题报告完整命中列表，按故障族汇总。对无答案题单报正确拒答率。端到端用必要观测覆盖率、根因命中率、缺证据误判率、未授权调用数衡量。延迟区分冷启动、预热和回放，报告样本量与 P50/P95。

### 基线复现（在 DBPilot 目录运行）

~~~powershell
git rev-parse HEAD
uv sync --frozen --extra dev --python 3.12
.\.venv\Scripts\python.exe -m pytest -q --tb=short
~~~

[测试配置](../tests/conftest.py) 使用测试 SQLite，关闭外部 LLM、Redis、Qdrant 和强制本地模型。通过上游测试仅代表离线基线。本机使用 Python 3.12.4 和 uv.lock 完成基线测试，163 项通过，4 条警告。训练、真实模型指标和目标数据库联调必须分别记录。第一项开发任务建议用固定回放把第 1 节四个场景写成失败测试，再实现新图。
