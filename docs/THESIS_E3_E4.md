# E3 × E4　跨频段共存中的发射谱与接收选择性

2026-12-16 · 合成过境实验 v1 · 对应[需求清单](THESIS_REQUIREMENTS.md) M01、M02、E01

**研究问题**　两条主信道间隔 170 MHz 时，发射谱肩与接收机通带外响应各自能否产生耦合？同时开启两项后，能否在同一时刻把总干扰追溯到具体频率区间？

**本次观察**　在这次合成过境中，两种机制单独出现时均有非零耦合。双方共同可见的 12 个采样点中，两项同时存在时 SINR 降幅的中位数为 0.01269 dB，最大值为 0.04801 dB。效应量较小，结论限于下述参数。12 个时刻来自同一次过境，不能当成 12 次独立试验。

![四组 SINR 降幅时间序列和共同可见时的中位数、最大值](../data/thesis-coexistence/spectral-factorial-v1/sinr.png)

## 1. 如何设置对照

使用 [V1 跨频段合成场景](../backend/app/services/coexistence.py)的 `out_of_band` 配置，经 [from_legacy](../backend/app/services/multiband_study.py) 转换后调用同一 V2 引擎。A 为期望下行，B 为另一个民用系统。两颗星的轨道、站点、历元和步长在各组保持一致。关闭 B 的两组基准只移除其发射实例。

| 参数 | 固定值与来源 |
| --- | --- |
| 轨道、站点 | A 高度 550 km、倾角 53°，B 高度 600 km、倾角 55°。合成接收站位于 0°、0°，最低仰角 10°。完整轨道参数见各组 JSON |
| 采样 | 从 2026-06-15 12:00:00 UTC 开始，每 20 秒采样，共 15 点。此为场景历元 |
| 信道 | A 为 [11975, 12025) MHz，B 为 [12195, 12245) MHz，两者均宽 50 MHz。A 信号与接收通带对齐 |
| 功率与传播 | A 与开启时的 B 各 30 dBm。固定等效发射、接收增益分别为 36、24 dBi，按发射谱段中点计算损耗。无多普勒移频。接收机噪声系数为 4 dB |
| T0 与 T1 | T0 的 B 仅在主信道发射。T1 沿用原场景两侧各宽 200 MHz 的谱肩，其功率谱密度相对主段低 30 dB。按总功率重新归一化，主段密度为 T0 的 50/50.4 |
| R0 与 R1 | R0 为矩形接收通带。R1 保留主通带单位响应，两侧各延伸 200 MHz，功率响应为 0.001，其余为零。为便于对照，宽度和衰减取与 T1 相同的合成值 |

两个仿真窗口、发射谱与滤波响应均未按设备测量值校准。选择对称的宽度和衰减是为了在同一场景下观察两种效应。这些参数不代表实际信道计划、标准限值或典型设备。必要带宽和适用频谱规范仍待论证。

## 2. 结果与统计口径

对每一时刻和同一目标链路，以相同接收机关闭 B 时的 SINR 减去开启 B 时的 SINR。由于该对照保持有效信号 S 与噪声 N 相同，降幅也等于 $10\log_{10}(1+I/N)$，其中干扰功率 I 与 N 使用 mW。统计时保留未四舍五入的逐点值。

| 组别 | B 的发射谱 | 接收响应 | 匹配基准 | 共同可见中位降幅 dB | 共同可见最大降幅 dB | A 可见中位降幅 dB |
| --- | --- | --- | --- | ---: | ---: | ---: |
| T0R0 | 矩形 | 矩形 | offR0 | 0 | 0 | 0 |
| T1R0 | 有谱肩 | 矩形 | offR0 | 0.00650 | 0.02456 | 0.00561 |
| T0R1 | 矩形 | 有通带外响应 | offR1 | 0.00626 | 0.02382 | 0.00540 |
| T1R1 | 有谱肩 | 有通带外响应 | offR1 | 0.01269 | 0.04801 | 0.01094 |

- **双方共同可见**　0 至 220 秒的 12 点，占全部采样点的 80%。三组非零降幅均在 0 秒达到最大值。
- **仅 A 可见**　240 秒时 B 已不可见，四组降幅均为 0。此点计入 A 可见的 13 点统计。
- **A 不可见**　260 和 280 秒保留 `target_not_visible`，功率降幅和 SINR 留空。零干扰的线性功率记为 0，对应 dBm 留空。

**为什么需要两个基准**　R0 和 R1 的等效噪声带宽分别为 50 和 50.4 MHz。首点关闭 B 时，SINR 分别为 12.17130 和 12.13669 dB，已相差 0.03461 dB。开启 T1 后，R1 的 SINR 为 12.08869 dB。若误用 R0 基准，就会把约 0.08261 dB 全部归因于 B。配对后的干扰降幅为 0.04801 dB。

## 3. 首点功率核算

T1R1 下，B 左谱肩范围为 [11995, 12195) MHz，接收机右侧通带外响应覆盖 [12025, 12225) MHz。对每个交集，使用传播后的功率谱密度乘以交集宽度和接收功率响应。

| 频率交集 MHz | 计算路径 | 宽度 MHz | 通过功率 mW | 占比 |
| --- | --- | ---: | ---: | ---: |
| [11995, 12025) | 谱肩进入主通带 | 30 | 2.835899 × 10⁻¹² | 50.62% |
| [12025, 12195) | 谱肩经通带外响应进入 | 170 | 1.607009 × 10⁻¹⁴ | 0.29% |
| [12195, 12225) | 主信号经通带外响应进入 | 30 | 2.750367 × 10⁻¹² | 49.09% |

三段在线性域相加得到约 5.602336 × 10⁻¹² mW，即 −112.51631 dBm。T1 会把部分主段功率分配到谱肩，R1 又引入谱肩和通带外响应的交集。直接相加两组单因素降幅会忽略这些变化和噪声基准差异。

## 4. 复现与证据

从 `backend` 运行[实验脚本](../backend/scripts/run_spectral_factorial.py)。输出目录必须为新路径。绘图使用 Matplotlib 和中文字体，本次为 Matplotlib 3.10.3、微软雅黑。去掉 `--plot` 可只生成数据。

```powershell
$out = Join-Path $env:TEMP ("em-e34-" + [guid]::NewGuid().ToString("N"))
python -B -m scripts.run_spectral_factorial --output $out --plot
python -B -m pytest -p no:cacheprovider -q tests/test_spectral_factorial.py
```

- [逐点数据](../data/thesis-coexistence/spectral-factorial-v1/samples.csv)包含六组共 90 行。[统计表](../data/thesis-coexistence/spectral-factorial-v1/summary.csv)包含四组对照。[版本和校验值](../data/thesis-coexistence/spectral-factorial-v1/manifest.json)记录模型版本、主要源码和结果文件的 SHA-256。
- 可直接导入多频段页或用 `scripts.run_multiband_study` 复算 [T0R0](../data/thesis-coexistence/spectral-factorial-v1/T0R0.json)、[T1R0](../data/thesis-coexistence/spectral-factorial-v1/T1R0.json)、[T0R1](../data/thesis-coexistence/spectral-factorial-v1/T0R1.json)、[T1R1](../data/thesis-coexistence/spectral-factorial-v1/T1R1.json)、[offR0](../data/thesis-coexistence/spectral-factorial-v1/offR0.json) 和 [offR1](../data/thesis-coexistence/spectral-factorial-v1/offR1.json)。本次用 Python 复算六个存档，结果均一致。
- [测试](../backend/tests/test_spectral_factorial.py)独立代入交叠宽度核查分段功率，验证发射总功率、等效噪声带宽、时间与链路配对、不可见状态和复算。T1R0 与 [V1 存档](../data/thesis-coexistence/acceptance-out-of-band/first-run.json)的 15 个时刻可见状态一致，12 个非零干扰点 dBm 最大绝对差为 0，13 个有效点 SINR 最大绝对差约 7.11 × 10⁻¹⁵ dB。
- 此次检验覆盖合成参数下的频谱耦合和同一过境的配对结果。后续应引入有来源的谱形与接收响应，重复不同几何条件，评估参数敏感性。
