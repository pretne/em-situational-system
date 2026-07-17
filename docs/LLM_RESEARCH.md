# PCF-RAG 科研实验

本项目实现 **PCF-RAG（Physics-Constrained Counterfactual RAG）** 方法 MVP。它不把“LLM + RAG”本身当作创新，而是研究两件事：用电磁仿真的反事实 SINR 敏感度选择最小充分证据，以及对 LLM 的原子陈述和动作执行确定性物理校验。

## 方法

证据图包含目标链路、卫星、干扰源、频谱冲突、传播损耗、风险阈值、安全边界和候选动作。目标状态、风险阈值和安全边界始终保留，其余证据按下式排序：

`score = 0.5 × counterfactual_sensitivity + 0.3 × topology_relevance + 0.2 × query_relevance`

选择器在 token 预算内贪心选取证据，并保存每个候选的分数、token 成本、入选原因、图哈希和证据哈希。

`llm_pcf_rag` 要求模型输出 JSON 原子陈述；`llm_pcf_rag_verified` 进一步校验实体、来源、数值、单位、SINR 风险映射、反事实方向/幅度和候选动作物理约束，只保留通过项。证据不足时返回明确拒答。

## 六组消融

1. `llm_ungrounded`：无证据。
2. `llm_evidence`：全量结构化证据。
3. `llm_evidence_rag`：全量 RAG 和反事实证据。
4. `llm_pcf_rag`：最小充分物理证据。
5. `llm_pcf_rag_verified`：PCF-RAG 加确定性验证。
6. `rules_baseline`：规则参考，不用于与 LLM 做公平能力排名。

新增指标包括原子陈述依据精度/召回率、数值一致率、反事实一致率、物理约束违反率、有效动作率、归一化决策后悔值、拒答准确率和每千 token 证据效率。重复次数不少于 5 时，按重复序号配对并以固定种子 `20260715` 做 2000 次 bootstrap，输出 95% 置信区间。

## 接口

证据选择预览：

```http
POST /api/v1/research/pcf-evidence/preview
Content-Type: application/json

{"question":"解释风险归因并建议动作","token_budget":1800}
```

完整基准：

```http
POST /api/v1/research/llm-grounding-benchmark
Content-Type: application/json

{
  "repetitions": 5,
  "token_budget": 1800,
  "bootstrap_samples": 2000,
  "seed": 20260715,
  "allow_online_llm": false,
  "require_fixed_model": true,
  "persist_artifact": true
}
```

## 命令行

离线运行默认覆盖 `demo_leo_v0`、`tle_demo_v0`、`real_data_demo_v0` 和 5/60/300 秒偏移，不依赖在线 TLE：

```powershell
cd backend
python scripts/run_llm_research.py --repetitions 5
```

单场景快速实验：

```powershell
python scripts/run_llm_research.py --scenario demo_leo_v0.json --offsets 5 --repetitions 1
```

正式在线实验必须在 `.env` 配置固定的 `LLM_MODEL`。`openrouter/free` 和自动路由默认被拒绝；仅探索性冒烟可显式放行：

```powershell
python scripts/run_llm_research.py --scenario demo_leo_v0.json --offsets 5 --variants llm_pcf_rag llm_pcf_rag_verified --repetitions 1 --online --allow-dynamic-router
```

输出目录为 `data/experiments/llm_grounding/`。每次实验生成 JSON、CSV 和 Markdown，记录原始回答、结构化声明、验证结果、选择轨迹、置信区间、请求模型、服务商实际模型、系统指纹、时延和 token；不会记录 API 密钥。

## 研究边界

自动评分不能替代领域专家盲评；单快照只能作为可行性实验。反事实仿真是模型内干预证据，不等同于统计因果证明。论文级结论应覆盖多个场景、时间偏移、干扰强度和固定模型，并报告人工盲评一致性。

## 当前正式结果

固定模型的单场景可行性实验、配对置信区间与实现修正记录见 [PCF-RAG 实验结果](PCF_RAG_EXPERIMENT_RESULTS_20260717.md)。
