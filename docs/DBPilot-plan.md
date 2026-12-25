# DBPilot 开发路线

[项目首页](../README.md) · [当前架构](ARCHITECTURE.md) · [原始改造方案存档](https://github.com/dy1226/DBPilot/blob/49a36702bdaadf11767f1b99613453316b63860a/docs/DBPilot-plan.md)

| 阶段 | 交付内容 | 验证入口 |
| --- | --- | --- |
| M1 | LangGraph 只读诊断与四组回放 | [端到端回放测试](../tests/e2e/test_diagnosis_replay.py) |
| M2 | 语料清单、混合召回、精排与快照发布 | [检索说明](DBPilot-M2.md) |
| M3 | 本机 MySQL、应用池及 Redis 采样，实时报告回查 | [联调说明](DBPilot-M3.md) |
| M4 | BGE 分类头训练、导出回载与固定候选对照 | [训练报告](DBPilot-M4.md) |
| M5 | 六类路由、工作台、SSE 和并发验证 | [交付说明](DBPilot-M5.md) |

## 尚未完成的工作

1. 用独立复核的脱敏工单建立新留出集，重点覆盖复制接收与回放线程、跨组件歧义和无答案问题。
2. 若真实问题暴露规则缺口，再评估 QLoRA 的收益与部署成本。当前仅生成意图指令数据，尚未训练适配器。
3. 扩展实验环境前，增加用户身份、目标授权、审计和报告保留策略。断线续跑和异步索引构建仍需独立任务管理。
