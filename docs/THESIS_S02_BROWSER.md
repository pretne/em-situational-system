# S02 多频段页面文件往返验收

2026-12-18 · [需求与验收清单](THESIS_REQUIREMENTS.md) · **通过**

在独立的本机 EM 服务上，使用 Microsoft Edge 159.0.4402.55 无头模式和 Playwright 1.66.0，完成 8 次“页面仿真 → 下载 → 刷新页面 → 导入原文件复算 → 再下载”。每次两份文件逐字节相同。8 组共 120 对样本，104 个有效点的 SINR 最大绝对差为 0 dB。

## 实际操作与检查

1. 运行 EM 的原始静态页面 `/static/coexistence.html#multiband` 和原有仿真接口。测试进程单独加载 `civil_multiband_v1.json`，使用临时数据目录和内存数据库，不切换正在使用的 EM 服务场景。
2. 分别运行页面自带三星示例、选择“当前 EM 场景”，以及从[双星对照实验](THESIS_E3_E4.md)导入四组结果和两组基准。核对每组首次仿真的全部样本与对应历史记录。
3. 点击“导出结果”，将浏览器实际下载的 `em-multiband.json` 保存在各组的 `before` 目录。刷新页面后点击“导入 JSON 复算”，由文件选择器选回同一路径。校验导入触发新的 `POST /api/v2/research/coexistence/simulate`，请求体等于下载包内的 `study`，8 次均返回 HTTP 200。
4. 再点击“导出结果”，将第二份下载存入 `after`。确认每份文件与对应仿真响应一致，初次下载的原件未改变，前后配置、假设、样本、逐源贡献和频段矩阵全部一致。用时间滑块遍历每组 15 个时刻，核对前后页面的接收状态、干扰功率、SINR 和降幅。
5. 归档后再用 Python 从八份首次下载读取配置，重算结果均与第二份下载一致。这是同一模型的跨入口复现检查，不验证实测精度。

## 结果

| 组别 | 正干扰 | 零干扰 | 目标不可见 | 浏览器下载原件 |
| --- | ---: | ---: | ---: | --- |
| 三星示例 | 13 | 0 | 2 | [首次](../data/thesis-coexistence/browser-roundtrip-20261218/demo/before/em-multiband.json) · [复算](../data/thesis-coexistence/browser-roundtrip-20261218/demo/after/em-multiband.json) |
| 当前 EM 场景 | 13 | 0 | 2 | [首次](../data/thesis-coexistence/browser-roundtrip-20261218/current/before/em-multiband.json) · [复算](../data/thesis-coexistence/browser-roundtrip-20261218/current/after/em-multiband.json) |
| T0R0 | 0 | 13 | 2 | [首次](../data/thesis-coexistence/browser-roundtrip-20261218/T0R0/before/em-multiband.json) · [复算](../data/thesis-coexistence/browser-roundtrip-20261218/T0R0/after/em-multiband.json) |
| T1R0 | 12 | 1 | 2 | [首次](../data/thesis-coexistence/browser-roundtrip-20261218/T1R0/before/em-multiband.json) · [复算](../data/thesis-coexistence/browser-roundtrip-20261218/T1R0/after/em-multiband.json) |
| T0R1 | 12 | 1 | 2 | [首次](../data/thesis-coexistence/browser-roundtrip-20261218/T0R1/before/em-multiband.json) · [复算](../data/thesis-coexistence/browser-roundtrip-20261218/T0R1/after/em-multiband.json) |
| T1R1 | 12 | 1 | 2 | [首次](../data/thesis-coexistence/browser-roundtrip-20261218/T1R1/before/em-multiband.json) · [复算](../data/thesis-coexistence/browser-roundtrip-20261218/T1R1/after/em-multiband.json) |
| offR0 | 0 | 13 | 2 | [首次](../data/thesis-coexistence/browser-roundtrip-20261218/offR0/before/em-multiband.json) · [复算](../data/thesis-coexistence/browser-roundtrip-20261218/offR0/after/em-multiband.json) |
| offR1 | 0 | 13 | 2 | [首次](../data/thesis-coexistence/browser-roundtrip-20261218/offR1/before/em-multiband.json) · [复算](../data/thesis-coexistence/browser-roundtrip-20261218/offR1/after/em-multiband.json) |
| 合计 | 62 | 42 | 16 | 8 对文件 |

[逐点差值表](../data/thesis-coexistence/browser-roundtrip-20261218/comparison.csv)保留原始数值和绝对差。信号与干扰功率各 104 对、噪声功率 120 对的最大差均为 0 mW。非零干扰的 62 对 dBm 读数最大差为 0 dB。42 个零干扰点的线性值为 0，dBm 留空。16 个不可见点不参与 SINR 统计。各组只与自己的复算结果配对，两个三星入口共用一段合成过境。

[校验清单](../data/thesis-coexistence/browser-roundtrip-20261218/manifest.json)记录浏览器版本、下载路径、文件大小及前后 SHA-256。八组组内哈希均相等。原先内置浏览器等待下载事件超时的原因尚未确定，本次覆盖 Edge 的真实文件下载和导入。

## 重跑

在 `backend` 目录用已安装项目依赖、Playwright 和 Edge 的环境运行[验收脚本](../backend/scripts/verify_multiband_browser.py)。本次将 Playwright 安装在临时目录，项目运行依赖保持不变。每次使用新输出目录。

```powershell
$out = Join-Path $env:TEMP ("em-s02-" + [guid]::NewGuid().ToString("N"))
python -B -m scripts.verify_multiband_browser --channel msedge --output $out
```

脚本会检查历史样本。若将来修改了仿真模型，应核实差异并单独版本化基线。
