# ABC 示例的数据来源与参数敏感性

2026-12-27　对应[毕设需求](THESIS_REQUIREMENTS.md) M01、E01

**主要结论**　默认三星示例中，B 占首点干扰功率的 80.30%。保持轨道、功率和接收机不变，只把 B 的单侧谱肩宽度由 200 改为 175 MHz，B 的占比就降至 40.40%，主要贡献源变成 C。因此，解释干扰来源排序时必须同时说明发射谱和接收机假设。

![三星干扰贡献与双星 SINR 降幅](../data/thesis-coexistence/spectral-sensitivity-v1/sensitivity.png)

## 1. 数据从哪里来

[默认示例](../backend/app/services/multiband_study.py)使用[双系统场景](../backend/app/services/coexistence.py)中的 A 和 B，再加入邻频工况的 C。三者均为固定的合成卫星。轨道位置、可见性、传播损耗和接收结果由 EM 计算。无真实卫星标识、实测频谱或接收机标定曲线。

| 项目 | 本次输入 | 依据和使用范围 |
| --- | --- | --- |
| 轨道 | A 为 550 km、53°，B 为 600 km、55°，C 为 580 km、54° | [FCC 21-48 第 4 段](https://docs.fcc.gov/public/attachments/FCC-21-48A1_Rcd.pdf#page=3)记录过 550 km、53° 的轨道壳层。A 的两个数值有同量级公开实例，未据此识别具体卫星。B、C 与相位等参数由原示例指定 |
| 频率 | A、B、C 中心频率分别为 12000、12220、12120 MHz，带宽均为 50 MHz | 11700–12150 和 12150–12700 MHz 为项目划分的两个窗口。默认频率用于分离同窗口和跨窗口两条路径 |
| 发射 | 每个载波 30 dBm，A 无谱肩，B 和 C 单侧谱肩分别宽 200、75 MHz，基准相对主段低 30 dB | 合成分段谱。每个发射源总功率固定为 1000 mW，主段与谱肩共同分配。宽度用于制造可手算的交集，衰减为压力测试假设 |
| 接收与传播 | 默认接收通带为矩形，噪声系数 4 dB。固定收发增益 24、36 dBi，谱段中点采样损耗 | [ITU-R SM.337-6 附件 1 式 (2)](https://www.itu.int/dms_pubrec/itu-r/rec/sm/R-REC-SM.337-6-200810-I%21%21PDF-E.pdf#page=2)给出发射谱与接收功率响应耦合的计算依据。本文用分段积分直接求通过功率。具体增益、响应与衰减均为假设 |
| 另设宽信道实验 | 240 MHz 信道，参考间隔为 250 MHz，边缘相距 10 MHz | [Humphreys 等，图 5 与 VII.A](https://arxiv.org/pdf/2210.11578#page=11)给出其研究的 Ku 下行信道尺寸。只借用宽度和间隔，中心频率平移到项目窗口，未采用该系统实际波形、站址或运营配置 |

[ITU-R SM.1541-7](https://www.itu.int/dms_pubrec/itu-r/rec/sm/R-REC-SM.1541-7-202409-I%21%21PDF-E.pdf#page=9)讨论了必要带宽与发射域边界的适用条件。本文的 50 和 240 MHz 表示模型信道宽度，不能直接充当监管判定所需的必要带宽。论文宜称原 B 工况为“合成跨窗口非期望发射耦合”。V1 保留原工况名以便复现。

## 2. 怎样复现实验

在 EM 的“多频段分析”页面依次使用“导入 JSON 复算”，对比[默认三星](../data/thesis-coexistence/spectral-sensitivity-v1/abc.json)、[B 单侧 175 MHz](../data/thesis-coexistence/spectral-sensitivity-v1/abc_b175.json)和 [B 单侧 170 MHz](../data/thesis-coexistence/spectral-sensitivity-v1/abc_b170.json)。把时间定位到 0 秒，观察来源贡献与耦合明细。此次已用 Python 与 V2 仿真路由分别复算 27 份新存档，配置、假设和样本均与存档一致。未对本批重复浏览器下载验收。

从 `backend` 目录批量重跑时使用新目录。生成图表需要 Matplotlib 与中文字体，省略 `--plot` 可仅生成数值和存档。

```powershell
$out = Join-Path $env:TEMP ("em-sensitivity-" + [guid]::NewGuid().ToString("N"))
python -B -m scripts.run_spectral_sensitivity --plot --output $out
python -B -m pytest -p no:cacheprovider -q tests/test_spectral_sensitivity.py
```

[脚本](../backend/scripts/run_spectral_sensitivity.py)生成 20 个实验配置，分别与只保留 A 的同站址、同接收机配置配对。完全相同的基准复用，合计 7 份。每次从 2026-06-15 12:00 UTC 开始，20 秒一步，共 15 点。[逐点表](../data/thesis-coexistence/spectral-sensitivity-v1/samples.csv)含 300 条实验记录，其中 260 条有效、40 条目标不可见。另存的基准样本未计入 300 条。

降幅为同一链路、同一时刻的无干扰 SINR 减去有其他发射源时的 SINR。以 $10\log_{10}(1+I/N)$ 独立核对，其中 I、N 均使用 mW。零干扰时不定义来源占比。目标不可见时保留状态并将降幅留空。

[统计表](../data/thesis-coexistence/spectral-sensitivity-v1/summary.csv)中的中位数与最大值按全体实验的共同可见时刻配对，取 0 至 200 秒的 11 个时刻。[清单](../data/thesis-coexistence/spectral-sensitivity-v1/manifest.json)给出配对关系、时间戳和 SHA-256。不同站址是同一过境的视角变化，时间点有相关性，不能当作独立重复试验。

## 3. 为什么 B 会从第一变成第二

A 的接收区间为 [11975, 12025) MHz，B 主信道下边缘为 12195 MHz，两者相距 170 MHz。B 左谱肩宽 200 MHz 时，落入 A 通带的部分宽 30 MHz。缩至 175 MHz 时只剩 5 MHz，缩至 170 MHz 时仅端点接触。C 主信道下边缘为 12095 MHz，相距 70 MHz。

| 三星组每次仅改一项 | 首点 B 占比 | 首点 SINR 降幅 dB |
| --- | ---: | ---: |
| 默认 | 80.30% | 0.03057 |
| B 谱肩宽 175 MHz | 40.40% | 0.01013 |
| B 谱肩宽 170 MHz | 0% | 0.00604 |
| B 谱肩衰减 20 dB | 97.44% | 0.22976 |
| B 谱肩衰减 40 dB | 29.10% | 0.00852 |
| C 谱肩宽 70 MHz | 100% | 0.02456 |

零贡献结论仅适用于此处矩形通带和有限谱宽假设。占比以 B 与 C 的通过功率之和为分母。C 退出时 B 的占比变为 100%，总降幅反而减小。

## 4. 双星模型对衰减和站址有多敏感

在[上一轮 T1R1](THESIS_E3_E4.md)上，B 每侧谱肩与接收机每侧通带外响应都宽 200 MHz。以 30 dB 为中心，各增减 10 dB，分段相对功率权重相应缩小或放大十倍。下表为配对 SINR 降幅中位数，单位 dB。

| B 谱肩衰减 | 接收端 20 dB | 接收端 30 dB | 接收端 40 dB |
| --- | ---: | ---: | ---: |
| 20 dB | 0.12729 | 0.07484 | 0.06914 |
| 30 dB | 0.07265 | 0.01443 | 0.00810 |
| 40 dB | 0.06671 | 0.00786 | 0.00146 |

两端同时提高衰减时，样例中的降幅中位数减小。只提高一端时，另一条耦合路径仍然存在。切换接收响应时，基准按新的等效噪声带宽重新仿真。

保持两端均为 30 dB、纬度 0°，站址经度分别取 −2°、0°、+2°。双方可见点依次为 11、12、13 个。取相同的 11 点，降幅中位数为 0.00975、0.01443、0.02048 dB。若 0° 组单独使用原有 12 个共同可见点，中位数恢复为 0.01269 dB，与上轮一致。

## 5. 借用公开信道尺寸后，出现了哪些边界情况

[宽信道参考组](../data/thesis-coexistence/spectral-sensitivity-v1/wide_gap10.json)将 A 中心平移至 12025 MHz，B 中心分别为 12275、12285、12305 MHz。两侧谱肩和接收端通带外响应均假设宽 20 MHz，衰减 30 dB。只有第一组使用论文的 10 MHz 保护带，另两组用于检验边界。

| 主信道间隙 | 有效交集 | 配对降幅中位数 dB |
| --- | --- | ---: |
| 10 MHz | 谱肩进入主通带、谱肩与通带外响应交叠、主信号进入通带外响应，各 10 MHz | 0.00020868 |
| 20 MHz | 仅剩谱肩与通带外响应交叠，宽 20 MHz | 2.1191 × 10⁻⁷ |
| 40 MHz | 两个有限支撑区间仅在端点接触 | 0 |

这说明只检查主信道重叠可能漏掉小功率贡献。40 MHz 时的零值由所设有限宽度决定，不能推出实际设备所需的保护带。宽信道与原 ABC 的中心、带宽、噪声和谱形均有变化，不据两组间的差异推断单一参数作用。

[回归测试](../backend/tests/test_spectral_sensitivity.py)覆盖旧存档一致性、交集宽度、功率守恒、配对、零值及复算。后续若拿到有依据的发射掩模、实测谱和接收曲线，应分别标明限值与实测值，再按相同口径重跑。
