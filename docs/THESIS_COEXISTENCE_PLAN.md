# 选题一实施计划

> 2026-12-16 更新。下表保留原阶段安排，最新进度和证据见[需求与验收清单](THESIS_REQUIREMENTS.md)。V2 已接入 EM 主流程，生成反馈与正式题集仍使用 V1。

课题名称为《低轨卫星频谱共存场景下多频段电磁干扰态势建模与大语言模型辅助仿真研究》。以 EM 为仿真底座，研究两套民用低轨系统的星地下行共存。首阶段使用合成场景和理想接收通带，发射谱采用可解释的分段近似，实验结果适用于所声明的参数和场景。

## 阶段与验收

| 阶段 | 实施内容 | 验收标准 |
| --- | --- | --- |
| 第 1 周，基线 | 固定 Walker 场景、历元和时间步，复测已有系统及智能场景入口。 | 记录环境、测试结果和快照关键指标。 |
| 第 2–3 周，物理模型 | 配置独立系统、信道、发射谱段与接收通带。复用可见性、链路预算、快照和仿真步进。以线性功率汇总同频主瓣、邻频泄漏和带外贡献。 | 无干扰、同频、邻频、跨频段泄漏四类工况可运行，可手算校验接收功率和 SINR，按时间、受扰链路、来源、频段导出。 |
| 第 4–5 周，生成闭环 | 自然语言生成类型化参数，检查字段、单位和场景意图。在隔离试跑中检测无可见链路、工况不符等问题，限制修正次数并显示记录。 | 可复现一次校验失败、一次试跑失败和修正成功流程，原草案及生成记录可追溯。 |
| 第 6–8 周，对照实验 | 用同一批盲测需求、同一仿真引擎比较人工、LLM 直接生成、LLM 加校验、LLM 加校验与反馈。输出统计与典型案例。 | 导出参数准确率、首次与最终有效率、场景意图满足率、执行成功率和各阶段耗时。固定真实模型 ID，标注超时、拒答以及模拟模型结果。 |

## 方法与实验口径

- 发射功率在各段内按平坦功率谱密度近似。每段的接收干扰贡献等于传播后功率乘以该段被接收通带覆盖的比例。各段互不重叠，源功率按线性单位分配，避免重复计入。信道重叠关系和发射分量分别记录。
- 先在相同几何条件下改变发射频谱，比较受扰功率与 SINR。随后用固定历元的 Walker 场景查看几何随时间变化时的结果。带外域术语参考 [ITU-R SM.1541](https://www.itu.int/rec/R-REC-SM.1541-7-202409-I/en)。
- 评测先冻结参考参数、等价判定及容差。人工参考配置可以核验功能，人工耗时须另行采集。正式模型对照需记录模型、提示词、采样设置和重复次数。离线模拟模型用于检查修正机制和评测脚本。
- 答辩演示用一个无主信道重叠而存在带外耦合的场景，展示发射谱段、接收通带、干扰贡献、试跑反馈和修正前后的变化。

## V2 多频段入口与复现

从 `backend` 启动下文的 EM 服务，打开 `/static/coexistence.html#multiband`。可选“三星双频段 · 合成示例”或已启用共存配置的“当前 EM 场景”。[模型方案](THESIS_MULTIBAND_MODEL.md)描述了发射谱、接收响应及按来源和频段汇总的方法。接口导出配置通过复算。2026-12-18 已完成 [Edge 页面下载和重新导入验收](THESIS_S02_BROWSER.md)，八组复算前后的下载文件分别逐字节一致。

从 `backend` 复算已有导出包时，每次使用新文件保存结果。

```powershell
$out = Join-Path $env:TEMP ("em-replay-" + [guid]::NewGuid().ToString("N") + ".json")
python -B -m scripts.run_multiband_study --input ../data/thesis-coexistence/multiband-acceptance/em-multiband-visualization.json --output $out
```

## V1 双系统基线与复现

原版 `demo_leo_v0.json` 在历元和步进 5 秒后均输出 142 条链路和 64 个频谱点。新增的研究模块独立运行，复用 EM 的轨道传播、可见性、传播损耗和噪声参数。两套合成系统各用一颗圆轨道卫星。首版只采集系统 A 接收点，以固定有效天线增益和理想矩形接收通带估算功率，不包含方向图、发射谱实测数据或多星调度。两个频率窗口为仿真配置，案例未经频率分配或标准限值合规评估。

从 `backend` 目录启动 EM 后，在频谱共存页选择“双系统实验”，也可以直接访问 `/static/coexistence.html#classic`。载入任一基准参数，点击“确认配置并仿真”，用滑块查看频谱、当前时刻的干扰贡献及 SINR，再下载结果 JSON。大模型流程沿用 EM 的模型网关，研究接口独立接收草案和确认后的配置。每个输入最多生成三次。网页的“预期工况”用于设定场景判定目标。“锁定已确认的参数”用于指定程序级约束，例如 `{"receiver_latitude_deg": 2, "receiver_longitude_deg": 4}`。候选配置违反已确认字段时，校验组会在试跑前拒绝，反馈组会收到具体字段差异并尝试修正。自由文本给出的其他参数仍由模型理解，并按正式题目的评分字段核对。

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
python -m pytest -q tests/test_coexistence.py
python -m scripts.run_coexistence_study --mode simulated --output ../data/thesis-coexistence/simulated
python -m scripts.run_coexistence_study --suite formal --mode simulated --repeats 2 --output ../data/thesis-coexistence/formal-simulated
python -m scripts.run_coexistence_study --suite formal --mode manual-packet --output ../data/thesis-coexistence/manual-packet
python -m scripts.run_coexistence_study --suite formal --mode online --repeats 3 --output ../data/thesis-coexistence/formal-online
```

四个默认工况首个可见样本的物理结果如下。

| 工况 | 主信道重叠（MHz） | 接收通带内干扰（dBm） | SINR（dB） |
| --- | ---: | ---: | ---: |
| 无其他系统发射 | 0 | 无 | 12.17 |
| 同频重叠 | 50 | −83.12 | 1.86 |
| 同频段邻频泄漏 | 0 | −123.19 | 12.17 |
| 跨频段带外泄漏 | 0 | −115.47 | 12.15 |

跨频段案例中，系统 B 的低侧谱段从 11995 MHz 开始，与系统 A 的接收通带 11975–12025 MHz 重叠 30 MHz。该算例按谱密度乘重叠带宽核对了功率积分。

## V1 对照实验进度

初步冒烟集保留 8 条合成需求。正式集 v1 有 12 条独立题目，四类工况各 3 条，覆盖混合单位、频带边界换算、相对参数、固定站址、固定频谱和自由参数。每题冻结明确指定的评分字段，多个物理有效的自由参数配置可以等价得分。若把题目用于提示词调试，应另留题目作为最终评测集。

三个模型组共享同一编号、同一轮次的首次模型输出，只有反馈组在后续调用中收到校验或试跑信息。`cases.csv` 记录每次的结构有效率、参数准确率、成功执行率和分阶段耗时。`full_task_met` 要求物理工况通过且所有指定评分字段正确。`summary.csv` 同时报告模型可用次数与整体表现，`attempts.json` 保存草案和失败原因。`manifest.json` 冻结题集和提示词的散列、模型 ID、采样设置和配对规则。

正式集的离线回放运行了两轮。反馈组 24 次中有 20 次通过全部要求，剩下 4 次因脚本尝试移动固定站址而被拒绝。这个回放用预设错误验证程序行为。2026 年 12 月 12 日复查时，配置的在线网关对最小请求和首道正式题均返回 HTTP 403 及 `SUBSCRIPTION_NOT_FOUND`。网关报告当前密钥所属组没有有效订阅。批次已停在首题，诊断见 `online-probe-20261212/manifest.json`。恢复该组的订阅或配置具备推理权限的网关凭证后，用同一版本题集运行 12 题 × 3 轮。若变更模型，新的批次单独记录实际模型 ID。真实模型表现及人工配置耗时待采集。

人工组将 `manual-packet/tasks.json` 与 `scenario_schema.json` 交给试做者，从阅读题目开始计时，到首次提交 JSON 为止。保留提交原稿和实测秒数。若放弃，`draft` 填 `null` 并保留时间。用匿名编号填写 `submission_template.json` 的 `participant`，然后用 `--manual-results` 导入。人工组统计实际提交结果。预先核对的参考配置单独输出为 `manual_reference`，用于核验仿真和评分。
