# EM 与 Inter 功能差异及对齐路线

本文记录 `em-situational-system` 与 `interference-digital-twin` 的功能差异、已经完成的对齐项和后续路线。当前原则是：功能能力向 `inter` 靠齐，但前端 UI 必须回到并延续 `em` 原有前端 UI 风格。也就是说，只吸收能力，不复制 `inter` 的布局方式。

## 对齐原则

- 功能对齐：兼容 `inter` 的实时快照、时间轴、频谱专题、预测、稀疏补全、Agent 和无前缀 API。
- UI 回归：保留 `em` 原来的 header 动作区、三维态势视图 + inspector、实时态势/实验评测/分析工具/图表监测四页结构。
- 嵌入式增强：新增能力只进入原有面板，例如在“当前链路与告警”卡片内加入态势时间控制，在“实时频谱”图表卡片内加入四视图切换。
- 不新增模块抽屉：不使用与 `inter` 类似的模块清单导航、任务胶囊、侧边抽屉或独立模块工作台。

## 差异总览

| 维度 | inter 优势 | em 现状 | 对齐状态 |
|---|---|---|---|
| API 形态 | `/snapshot`、`/get_links`、`/get_sinr`、`/get_spectrum` 等无前缀接口，方便大屏直接消费 | 原生接口集中在 `/api/v1/*`，结构更工程化 | 已新增 `inter-compatible` 无前缀兼容层 |
| 时间轴与回放 | 24 小时时间轴、播放/暂停、步进、指定时间快照 | 原有实验 case 回放较强，实时态势缺少时间控制 | 已加入实时 24 小时时间轴，嵌入“当前链路与告警”原有卡片 |
| 频谱专题图 | 瀑布、占用、PSD、冲突四视图 | 原有实时频谱线图和频谱资源摘要 | 已加入频谱四视图，嵌入“实时频谱”原有图表卡片 |
| 模块工作台 | 侧边栏/抽屉按模块清单组织 | em 原有四页工作区更符合当前平台定位 | 不复制该布局；相关能力分散到原有实时态势、分析工具、图表监测和实验评测页面 |
| 轨道/星座入口 | Walker、TLE、六根数入口更直观 | 后端已有 Walker/TLE/轨道元素导入，前端已有分析页入口 | 保持在“分析工具”原卡片中增强 |
| 传播链路展示 | 强调 SNR/SINR/INR/BER/容量/可用性/ITU 链路预算 | 后端已有字段，前端展示仍较概括 | 后续在原 inspector 和链路卡片内增强 |
| 干扰源展示 | 干扰源分类、样式、复合影响在 UI 中更突出 | 后端已有多源干扰，前端摘要较轻 | 后续在“频谱资源”和“风险热力”原卡片中增强 |
| 风险与热力 | 抽屉内有风险维度、热点、告警溯源 | em 后端五维风险、热力图、告警更工程化 | 保持“风险热力”原卡片并继续细化 |
| AI Agent | 浮动聊天面板和快捷问题 | em 已有 Agent 面板和接口 | 保持原 AI Agent 卡片 |
| 实验评测 | inter 较弱 | em 有实验创建、批量运行、case replay、导出、指标对比 | em 保持优势 |
| 数据与部署 | 本地 MVP 为主 | 真实数据导入、场景模式、Docker、PostgreSQL/Redis、验收测试更完整 | em 保持优势 |

## 已完成对齐项

1. `inter-compatible` API 层
   - 位置：`backend/app/api/routes.py`
   - 覆盖：`/snapshot`、`/get_spacetime`、`/get_links`、`/get_interference`、`/get_sinr`、`/get_propagation`、`/get_risk`、`/get_heatmap`、`/get_spectrum`、`/get_spectrum_resources`、`/get_prediction`、`/prediction/forecast`、`/sparse/*`、`/generate_constellation`、`/tle/*`、`/orbit/*`、`/agent/*`、`/query` 等。
2. 实时 24 小时时间轴
   - 位置：`frontend/static/index.html`、`frontend/static/js/pages/DashboardPage.js`
   - 能力：播放/暂停、前后步进、拖动时间点、调用 `/snapshot?time_s=&step_s=`、导出当前兼容快照。
   - UI：嵌入原“当前链路与告警”面板，不改变 header、三维视图和四页布局。
3. 频谱四视图
   - 位置：`frontend/static/index.html`、`frontend/static/js/pages/DashboardPage.js`
   - 能力：瀑布热力、频段占用、PSD 曲线、冲突风险柱状图。
   - UI：嵌入原“实时频谱”图表卡片的标题操作区。
4. 前端布局回归
   - 已移除新增的任务胶囊、模块抽屉、独立任务面板和大时间条。
   - 保留原页面结构：实时态势、实验评测、分析工具、图表监测。
5. 回归测试
   - 位置：`backend/tests/test_system.py`
   - 覆盖：后端兼容 API、核心快照结构、前端静态契约、原布局保留、禁止模块抽屉回归。

## 后续路线

| 优先级 | 工作项 | 目标 |
|---|---|---|
| P1 | 原卡片内容细化 | 在当前链路、频谱资源、风险热力、AI Agent 等原卡片中补齐链路预算、干扰源、风险解释 |
| P1 | 浏览器截图验收 | 确认 Cesium、原 inspector、原四页布局、嵌入式时间轴和频谱四视图无布局重叠 |
| P2 | 导出能力增强 | 补齐受扰链路、风险统计、预测报告等导出能力，但保持 `em` 命名和报表结构 |
| P2 | 频谱过滤器 | 在“实时频谱”卡片或“频谱资源”卡片内加入链路类型、区域、频段、风险阈值过滤 |
| P3 | 样式归档 | 将少量内联增强样式整理到 `styles.css`，继续沿用原有色彩和卡片体系 |

## 验证命令

```powershell
node --check frontend\static\js\pages\DashboardPage.js
node --check frontend\static\js\main.js
$env:DATABASE_URL='sqlite:///:memory:'; python -m pytest backend\tests\test_system.py -q
```