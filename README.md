# DBPilot

**面向 MySQL 和 Redis 的只读运维 Agent。** 输入故障现象，DBPilot 会检索排查手册，读取对应的观测数据，并给出判断、缺失证据和下一步建议。

[快速启动](#快速启动) · [M6 模型接入](docs/DBPilot-M6.md) · [M7 多步诊断](docs/DBPilot-M7.md) · [M8 对话记忆](docs/DBPilot-M8.md) · [系统架构](docs/ARCHITECTURE.md) · [实时联调](docs/DBPilot-M3.md) · [精排实验](docs/DBPilot-M4.md) · [路由评测](docs/DBPilot-M5.md) · [MIT 许可](LICENSE)

> 订单服务频繁出现数据库连接超时，但 MySQL 的 CPU 使用率很低，应该先查哪里？

用同一句话分别运行回放 A、B、C。三组数据对应三种处理方式。

| 回放 | MySQL 连接 | 应用连接池 | 判断 |
| --- | --- | --- | --- |
| A | 200 / 200，新增拒绝 12 次 | 活跃 6 / 10，无等待 | 实例达到连接上限，先核对连接来源 |
| B | 28 / 200，无新增拒绝 | 活跃 10 / 10，4 人等待 | 应用池更可能是瓶颈，检查连接持有和归还路径 |
| C | 28 / 200，缺少拒绝增量 | 无观测 | 缺少有效窗口和池数据，暂不归因 |

![DBPilot 工作台展示回放 B 的连接池等待、观测值和知识依据](docs/assets/console.png)

## 快速启动

准备 Python 3.12 和 [uv](https://docs.astral.sh/uv/)。默认回放使用本地 SQLite 和内存检索，无需 API 密钥、GPU、Node.js 或外部数据库。

```bash
git clone https://github.com/dy1226/DBPilot.git
cd DBPilot
uv sync --frozen --extra dev --python 3.12
uv run --no-sync uvicorn app.asgi:app --host 127.0.0.1 --port 8000
```

打开[诊断工作台](http://127.0.0.1:8000/)，选择回放并点击「开始分析」。回放 D 展示 Redis 命中率下降时，如何区分内存淘汰与自然过期。也可以直接问「MySQL 死锁 1213 是什么？」查看知识引用。

只想在终端验证四个场景，可以在仓库根目录运行以下命令，无需预先启动服务。

```bash
uv run --no-sync python -X utf8 -m scripts.dbpilot_demo
```

已有工作区升级时，请移除旧的 `DOMAIN=customer` 配置。若已有旧版索引，执行 `uv run --no-sync python -m scripts.dbpilot_index build` 后重启服务。可选配置见 [.env.example](.env.example)。

## 可选的模型辅助诊断

配置好环境变量 `DEEPSEEK_API_KEY` 后，在 PowerShell 中设置 `$env:DBPILOT_LLM="true"`，再启动服务。选择回放 B，输入「MySQL 连接池好像满了，帮我分析原因」。工作台会先展示本地判断，再逐段展示模型解读、核查建议及 Token 用量。详见 [M6 配置、数据边界与回退](docs/DBPilot-M6.md)。

## 多步诊断与工具调用

启动前在 PowerShell 设置 `$env:DBPILOT_AGENT="true"`，工作台会增加 E、F 两个场景。回放 E 从连接池检查转到锁等待，回放 F 从淘汰与过期检查转到慢日志。展开每轮记录可查看采样时间、工具和证据。只开启此开关使用本地规则，同时启用 M6 可让模型选择下一项检查。详见 [M7 演示和预算设置](docs/DBPilot-M7.md)。

## 连续追问

默认开启对话记忆。选回放 B 诊断后试试「那应该怎么解决？」或「刚才连接池等待人数是多少？」。系统会标明引用的轮次。发送「再查一次」会重新执行最近的查询或诊断。切换场景或点击「新对话」即可开始新的会话。API 调用方可复用 session_id，实时请求仍须逐次鉴权。见 [M8 使用说明](docs/DBPilot-M8.md)。

## 系统架构

![DBPilot 在线路由、混合检索、观测判因和离线实验架构](docs/assets/architecture.svg)

- **怎么查**　LangGraph 按六类意图分流。知识问答返回原文和引用，指标查询只读取对应探针，诊断需要匹配的手册和观测。变更请求直接拒绝。
- **依据从哪里来**　[公共知识库](corpus/dbpilot/manifest.jsonl) 有 28 张机制卡、4 份排查手册和 8 个模拟案例，共 48 个片段。按组件和文档类型过滤后，用 BM25 和向量双路召回，RRF 融合，再精排。
- **如何避免误判**　手册提供排查步骤，故障结论来自[证据规则](app/agents/dbpilot/evidence.py)。缺测、计数回退和窗口不完整时保留不确定性。现场指标不写入公共索引。

[查看架构详解、诊断时序和索引发布流程](docs/ARCHITECTURE.md)

## 调用 API

在 [Swagger UI](http://127.0.0.1:8000/docs) 中调用 `POST /api/v1/chat`，请求体如下。

```json
{"message":"订单服务拿数据库连接超时，帮我分析原因","replay_id":"B"}
```

核对返回的 `diagnosis.finding` 是否为 `pool_wait`，再查看 `observations` 中的实例和连接池数据，以及 `citations` 中的证据编号。缺失项和建议分别位于 `diagnosis.missing` 与 `diagnosis.next_step`。

| 接口 | 用途 |
| --- | --- |
| `POST /api/v1/chat/stream` | SSE 节点进度和最终报告 |
| `POST /api/v1/knowledge/search` | 独立检索，可指定组件、文档类型和是否精排 |
| `GET /api/v1/diagnoses/{run_id}` | 凭实验令牌回查已保存的实时报告 |
| `GET /api/v1/ready`、`GET /api/v1/capabilities` | 检查依赖、检索后端和索引版本 |
| `GET /metrics` | Prometheus 请求数、延迟和路由统计 |

## 实验与复现

| 主题 | 已验证的结果 | 复现入口 |
| --- | --- | --- |
| 检索 | 默认采用哈希向量和词项重排，可选 BGE 与 Qdrant | [索引、发布与回滚](docs/DBPilot-M2.md) |
| 实时诊断 | 本机实验覆盖连接池等待、行锁冲突、自然过期与慢日志 | [MySQL 和 Redis 联调](docs/DBPilot-M3.md) |
| BGE 精排 | 18 道合成测试题上，RRF 的 Recall@5 为 14/18，加入原始精排后为 17/18。分类头微调后仍为 17/18，保留原模型 | [训练流程](docs/DBPilot-M4.md) · [逐题结果](docs/DBPilot-M4-results.json) |
| 意图路由 | 36 道合成测试题上，规则和 DeepSeek 的 Macro-F1 分别为 1.000 和 0.972。默认使用规则，已生成指令数据，未训练 QLoRA | [路由与压测](docs/DBPilot-M5.md) · [错误样例](docs/DBPilot-M5-results.json) |

这些结果来自小规模合成样本和本地实验。各阶段语料和题集不同，数据不能直接用于推断生产准确率或吞吐量。

## 开发与验证

```bash
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python -m mypy
uv run --no-sync python -m pytest -q --cov=app --cov=eval --cov-fail-under=70
```

[服务代码](app/) · [工作台](app/console/) · [数据集](datasets/dbpilot/) · [实验脚本](scripts/) · [测试](tests/) · [开发路线](docs/DBPilot-plan.md)

**使用边界**　实时采样默认关闭。启用后只连接本机预设实验目标，使用共享实验令牌。系统没有生产级多租户鉴权，请将服务绑定到回环地址。默认关闭在线模型。启用后，问题和回放证据可能发送给配置的模型服务。实时请求还需要单独开启 DBPILOT_LLM_LIVE 才会使用模型。请勿输入敏感信息。

## 许可与致谢

DBPilot 基于 [JEen-wang / Adaptive-RAG](https://github.com/JEen-wang/Adaptive-rag) 改造，保留原作者版权声明，沿用 [MIT License](LICENSE)。
