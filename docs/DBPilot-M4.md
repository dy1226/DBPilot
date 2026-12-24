# M4 · DBPilot 精排微调实验

目标是验证已有召回结果能否通过领域训练改善排序。使用本地 BAAI/bge-reranker-base，冻结 XLM-R 编码器，更新分类头的 dense 和 out_proj。默认 BGE 配置继续加载原始模型。离线模式仍使用词项重排。

## 数据和审核

[语料清单](../corpus/dbpilot/manifest.jsonl) 含 40 篇知识文档、48 个片段。16 张新增卡片覆盖握手失败、临时表、元数据锁、复制、客户端和持久化。每张卡片在清单中保留参考链接。新指标仅用于知识问答，未增加实时探针。

[分组和标签](../datasets/dbpilot/rerank/groups.jsonl) 是本次划分的唯一来源。以目标文档为分组单位，case_group_id 与文档 ID 一致。每组共用直接证据和不适用证据清单。先划分，再扩写。每个集合中两个组件各占一半。

| 集合 | 组数 | 种子问题 | 最终查询 | 用途 |
| --- | ---: | ---: | ---: | --- |
| train | 24 | 96 | 576 | 每题原句加五个口吻前缀 |
| dev | 6 | 18 | 18 | 元数据锁、主机阻断、客户端、持久化等，选轮次 |
| test | 6 | 18 | 18 | MySQL 和 Redis 复制，最后对照 |

上述问题和相关性均为合成草稿，尚无独立人工复核。扩写只改变语气，不能视作 576 个独立故障。训练目标和负例均不能使用开发集或测试集文档。候选检索可见全部知识卡。原 M2 的 40 条题目只用于查重，涉及的知识主题与训练集有交集。种子经过 NFKC、大小写、标点归一化检查，跨集相似度达到 0.85 时中止。该规则无法保证语义近重复全部消除。

正式运行前逐组复核每个问题和每个负例，发现问题之间标签不一致时应先修订分组。确认后把 review 设为 approved，填写 reviewer。仅合成实验使用 --allow-synthetic。脚本拒绝证据不存在、跨集证据、重复标签和部分敏感格式，真实日志仍须人工脱敏。

## 固定候选与训练

- 用 bge-small-zh-v1.5 和 BM25 分别取前 20，RRF 常数 60，融合后取前 20。评测按全库检索，线上按组件和文档种类过滤，二者口径不同。
- 训练额外对两路全深度结果做 RRF。只在显式 0 级候选里按该排名取前两条，2 级为正例，1 级和未标注均不参与二分类。共 576 个正例、1,152 个负例。其中 873 个负例也在常规 RRF 前 20，另 279 个来自深层候选。11 个训练正例未进前 20，训练时补入。评测不补候选。
- 每个评测问题只标注一张直接证据卡。未标注候选在计算排名指标时没有得分，可能低估其他有帮助的证据。默认查询都可回答，未测拒答能力。
- 固定种子 42，最大长度 512，CPU 5 线程。冻结编码器并缓存句对首 token 的隐藏向量，训练时开启分类头 dropout。使用 AdamW、学习率 1e-5、batch 16、BCEWithLogitsLoss，跑两轮。两轮开发集 nDCG@5 均为 0.9795，平局导出第一轮。开发集未超过原模型，保留原始配置。

## 实测结果

[逐题排序、耗时与分组结果](DBPilot-M4-results.json) 对应快照 766926efdab433cd39a3，基础模型 bge-reranker-base@15a31e84404a2b21，实验模型 tuned@3f243566098ae039。本地 Python 3.12.4、PyTorch 2.14.1+cpu、sentence-transformers 3.4.1、transformers 4.57.6。

| 集合 | 方法 | Recall@20 | Recall@5 | MRR@5 | nDCG@5 | P50 / P95 毫秒 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| dev | RRF | 1.0000 | 0.9444 | 0.8750 | 0.8923 | — |
| dev | 原始精排 | 1.0000 | 1.0000 | 0.9722 | 0.9795 | 1368.9 / 1490.4 |
| dev | 微调精排 | 1.0000 | 1.0000 | 0.9722 | 0.9795 | 1346.7 / 1480.2 |
| test | BM25 | 0.9444 | 0.8889 | 0.8056 | 0.8274 | — |
| test | 向量 | 0.8889 | 0.7222 | 0.5481 | 0.5916 | — |
| test | RRF | 1.0000 | 0.7778 | 0.6065 | 0.6496 | — |
| test | 原始精排 | 1.0000 | 0.9444 | 0.8611 | 0.8829 | 1347.4 / 1563.2 |
| test | 微调精排 | 1.0000 | 0.9444 | 0.8611 | 0.8829 | 1321.8 / 1462.0 |

测试集 MySQL、Redis 各 9 题，两种精排的 nDCG@5 分别为 0.8069 和 0.9590。RRF 把全部直接证据召回，但前五名只有 14 题命中。增加原始精排后达到 17 题，微调未带来额外收益。两种精排都把“relay log 增长却不执行要查哪个错误”的 mysql_applier#main 排在第 14，首位误命中连接排查手册。下一版可独立采集接收与回放线程混淆的训练样本，用新的留出集评估。

耗时只测预热后服务精排提供器处理每题 20 条候选的时间，单并发，不含模型加载、检索或网络。每组仅 18 次，最近秩 P95 对应最大值，不能据此宣称加速。回载后 20 个开发样本的排序完全一致，最大绝对分差约 3.9e-7。Transformers 加载导出模型时提示 Mistral 正则警告，实际模型为 XLM-R，逐一对比 612 条查询和 48 个片段的 tokenizer.json 编码，未发现 token ID 差异。

## 复现

从 [M2 说明](DBPilot-M2.md) 指定的模型版本准备本地权重，先检查 data/local/models 下有 bge-small-zh-v1.5 和 bge-reranker-base。使用仓库 uv.lock 与服务共用已锁定的 rerank 依赖。以下命令在仓库根目录的 PowerShell 运行，重复训练会覆盖 data/local/m4 中的同名产物。

~~~powershell
uv sync --frozen --extra dev --extra rerank --python 3.12
$env:HF_HUB_OFFLINE="1"
$env:OMP_NUM_THREADS="4"
uv run --no-sync python -X utf8 -m scripts.dbpilot_mine --allow-synthetic
uv run --no-sync python -X utf8 -m scripts.dbpilot_fit --allow-synthetic
uv run --no-sync python -X utf8 -m scripts.dbpilot_compare
~~~

生成文件都在 data/local/m4，Git 忽略本地模型和实验中间产物。

| 文件 | 内容 |
| --- | --- |
| snapshot.json | 语料快照、证据原文、嵌入模型和分组 |
| queries.jsonl | 各路原始排名、查询、评价标签和索引版本 |
| pairs.jsonl | 文本对和浮点标签，可按 qid 回查负例来源 |
| features-*.pt | 基于原始模型和输入文本对缓存的特征 |
| fit.json、tuned/ | 每轮开发指标、核验样本、模型标识与完整导出权重 |
| comparison.json | 逐题排序、耗时和分组件指标 |

### 本地接入与回滚

已有 M2/M3 索引需重新构建后重启服务。下面的实验配置只对当前 PowerShell 会话生效。

~~~powershell
$env:DOMAIN="dbpilot"
$env:DATABASE_URL="sqlite+aiosqlite:///./data/local/dbpilot.db"
$env:DBPILOT_BACKEND="bge"
$env:LOCAL_EMBEDDING_MODEL="data/local/models/bge-small-zh-v1.5"
$env:CROSS_ENCODER_MODEL="data/local/m4/tuned"
uv run --no-sync python -m scripts.dbpilot_index build
uv run --no-sync python -m uvicorn app.asgi:app --port 8000
~~~

停止服务后将 CROSS_ENCODER_MODEL 改回 data/local/models/bge-reranker-base，再启动服务。仅更换精排模型无需重建向量索引。默认离线模式用 DBPILOT_BACKEND=offline 单独构建。
