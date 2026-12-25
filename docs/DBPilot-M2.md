# M2 · 知识检索与可复现实验

本阶段可以独立检索证据，或让聊天接口根据问题类型选择资料。诊断仍使用 A–D 四组只读回放。知识问答返回文档片段，不调用生成模型。回放判因仍根据观测规则完成，检索提供排查依据。

## 1. 在仓库根目录启动

~~~powershell
uv sync --frozen --extra dev --inexact --python 3.12
$env:DOMAIN="dbpilot"
$env:DBPILOT_BACKEND="offline"
$env:DATABASE_URL="sqlite+aiosqlite:///./data/local/dbpilot.db"
uv run --no-sync python -m scripts.dbpilot_index build
uv run --no-sync python -m eval.dbpilot_runner
uv run --no-sync uvicorn app.asgi:app --host 127.0.0.1 --port 8000
~~~

只需试用时可跳过 build，首次启动缺少活动版本会初始化一次。默认按模型分目录保存快照，缓存目录在 data/local/dbpilot-index。API 进程固定读取启动时版本，发布或回滚后重启服务。不要把评测题、回放文件、训练输出、真实账号或 SQL 日志放进语料清单。

### 使用真实模型

本机已在 data/local/models 下准备权重。其他机器先安装依赖，并将下列两个版本分别放入同名目录。也可移除两个本地路径环境变量和 HF_HUB_OFFLINE，让加载器使用默认远程模型 ID。严格复现应使用相同版本的本地文件。

- [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5/tree/7999e1d3359715c523056ef9478215996d62a620) 编码为 512 维向量。
- [BAAI/bge-reranker-base](https://huggingface.co/BAAI/bge-reranker-base/tree/2cfc18c9415c912f9d8155881c133215df768a70) 对问题与候选文本联合打分。

~~~powershell
uv sync --frozen --extra dev --extra rerank --python 3.12
$env:DOMAIN="dbpilot"
$env:DBPILOT_BACKEND="bge"
$env:LOCAL_EMBEDDING_MODEL="data/local/models/bge-small-zh-v1.5"
$env:CROSS_ENCODER_MODEL="data/local/models/bge-reranker-base"
$env:HF_HUB_OFFLINE="1"
$env:OMP_NUM_THREADS="4"
uv run --no-sync python -m scripts.dbpilot_index build
uv run --no-sync python -m eval.dbpilot_runner
~~~

再按上方 uvicorn 命令启动即可。模型未加载成功时，bge 模式抛出错误，避免把哈希向量和词项重排算进真实模型实验。offline 模式始终使用哈希向量与字符重合度，便于无权重测试。GET /api/v1/capabilities 可核对检索模型、精排后端和索引版本。llm 为 offline 表示生成模型未启用，与检索模型独立。

## 2. 排查一次检索

在 [Swagger](http://127.0.0.1:8000/docs) 中选择 POST /api/v1/knowledge/search。以下请求只在 MySQL 机制卡中检索，top_k 允许 1–10，默认 5。

~~~json
{"query":"ERROR 1205 后整个事务都会回滚吗？","component":"mysql","kind":"card","top_k":3}
~~~

先看 results 中的 content，再看 metadata.evidence_id 与 revision。证据 ID 对应逻辑小节，revision 表示文件内容版本，chunk_id 还包含片段序号。index_version 定位整套向量和文档。metadata.reference 供核对背景机制，模拟案例的现象和数值不是官方文档里的事故记录。排名分数只用于同一重排器内的相对排序，不代表根因概率。

聊天接口可用「MySQL 死锁 1213 是什么」「Redis 延迟怎么排查」「Redis 扩容后命中率下降，有类似案例吗」分别验证机制卡、SOP、案例路由。接口按规则识别组件，跨组件问题会追问。独立检索接口要求显式指定 mysql 或 redis，适合调试路由之外的检索结果。当前只允许公开资料，不提供私有库或生产认证。

## 3. 添加资料与发布索引

[语料清单](../corpus/dbpilot/manifest.jsonl) 是唯一入口。初始资料覆盖 MySQL 8.4 的连接与锁，以及 Redis 7.2 的淘汰、过期和延迟。每类语料包含独立 Markdown 文件，路径使用 kind/id.md。新增时可复制清单中同类记录，修改 ID、路径、版本和参考 URL，保持 scope 为 public、usage 为 retrieval。每个组件当前只有一个资料版本，不支持多版本兼容推断。

| 类型 | 数量 | 组织方式 |
|---|---:|---|
| card | 28 | 单主题机制卡，保留错误码和变量名，锚点 main |
| sop | 4 | 二级标题固定为确认范围、核对证据、停止条件，分别映射 scope、checks、stop |
| incident | 8 | 自编模拟案例，按现象、观测、判断三段整体召回，锚点 case |

每段附原标题，超过 420 字符才继续切块。M2 初版共 32 块，M4 扩充后共 48 块。下方 M2 实验使用初版语料。修订内容应保持逻辑 ID 和锚点不变。删除时先移出清单，重新构建即可排除旧片段。若删除了评测目标，同步复核原问题标注并建立新评测版本。

~~~powershell
uv run --no-sync python -m scripts.dbpilot_index build
uv run --no-sync python -m scripts.dbpilot_index list
uv run --no-sync python -m scripts.dbpilot_index activate --version <list输出中的版本号>
~~~

构建时按内容复用当前快照内的向量，新文本分批编码。写入临时文件后原子替换，回读校验模型、维度、向量数和快照摘要，再切换 active 指针。构建报错保留原指针。BM25 从同一快照重建，运行中的进程不会跟随指针变化。建议单写者发布。本地模型目录按权重和配置指纹隔离，远程模型 ID 未固定修订时应使用新索引目录。

默认采用内存向量库。DBPILOT_QDRANT_URL 可选 :memory: 或独立 Qdrant 服务地址，启动时把已选快照写入独立的 dbpilot_版本号 集合，使用 metadata 过滤。增量复用发生在编码阶段，远端启动仍执行全量 upsert。旧版本不会自动清理。检索按组件、文档类型先过滤再排序，两路分别取最多 20 项，RRF 使用 k=60。DBPilot 不缓存跨请求检索结果。现场指标不进索引。

## 4. 评测口径

[评测集](../datasets/dbpilot/gold/retrieval.jsonl) 包含 40 道自编中文问题，每题标注一个直接相关证据（2）和一个辅助证据（1）。尚未经过独立人工复核，未标注候选在本实验按 0 计，可能低估其他有效答案。仅作开发回归，不作为训练数据，也不能当作生产准确率。

[评测脚本](../eval/dbpilot_runner.py) 在全库检索，不预先提供组件或类型，单独比较 BM25、向量、RRF 和重排。RRF 前 20 是重排的固定输入。Recall@5 对两个标注证据计分，MRR@5 只看直接相关证据，nDCG@5 按两级相关度计分。按证据 ID 去重。报告中的 pipeline_p95_ms 包含检索与精排，不含模型初始化和 HTTP 请求。逐题排名保存在 eval/reports/dbpilot-offline.json 和 dbpilot-bge.json，重跑同模式覆盖本地报告。

## 5. 本机结果与误差分析

语料版本为 e1cd921055417eb15113（BGE）和 6eaf3e29f7e1851b3ce5（离线）。评测题版本为 ae05dee280702e9e2e1e。使用 Python 3.12、CPU、4 个 OpenMP 线程进行真实模型实验。没有使用领域微调。

| 实验组 | Recall@5 | MRR@5 | nDCG@5 |
|---|---:|---:|---:|
| BM25 | 78.75% | 0.8313 | 0.8122 |
| 哈希向量 | 35.00% | 0.3271 | 0.3416 |
| BM25 + 哈希向量 + RRF | 58.75% | 0.5225 | 0.5586 |
| 离线融合再按字符重合度重排 | 77.50% | 0.8175 | 0.7938 |
| BGE 向量 | 76.25% | 0.7917 | 0.7884 |
| BM25 + BGE 向量 + RRF | **82.50%** | 0.8375 | **0.8375** |
| BGE 融合再经 bge-reranker-base | 77.50% | **0.8621** | 0.8281 |

真实模型融合的候选 Recall@20 为 97.5%（78/80）。32 个片段中选 20 个的覆盖率不能外推到大规模语料。完整检索加精排 P95 为 1731.44 毫秒，仅反映这次单机、顺序运行的 40 条输入。

- q07 询问应用池等待，重排后主证据从第 3 升到第 2，但辅助材料 mysql_pool#main 掉出前五。q20 和 q39 也出现第一条命中案例、机制卡被挤掉的情况。
- q22 和 q29 的辅助证据未进入融合候选前 20，精排无法补回。下一轮先复核辅助证据标注和候选覆盖，避免把合理的其他解释当作负样本。
- 需要多条证据时，可在知识检索请求中设置 "rerank":false，直接返回融合结果。默认 true 更适合观察第一条直接证据的排序。该结论仅限于本次全库对照，带组件过滤的接口仍需单独评估。
