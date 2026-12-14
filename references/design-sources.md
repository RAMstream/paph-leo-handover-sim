# 设计与研究来源登记

适用规则见 [AGENTS.md](../AGENTS.md)。新研究或界面改动先登记交付位置、来源及定位、沿用内容、适配理由、许可、实际输入和验收入口。

现行 A4 版的文稿、统计图和领域文献见[研究报告的参考与取舍](report-edition.md)。图 5 展示 Carbon 工作台的回放；旧版控制台见表中的 Open MCT 归档。

| 交付位置 | 固定来源与定位 | 沿用；本项目适配及原因 | 许可与署名边界 | 实际输入 → 验收入口 |
|---|---|---|---|---|
| **现行控制台**：`App`、表单、任务索引、状态与控件 | IBM Carbon [`@carbon/react` 1.122.1：UIShell](https://github.com/carbon-design-system/carbon/tree/a2cee90e7ac2c531ba390be017ba1dcbb110ae21/packages/react/src/components/UIShell)、[DataTable](https://github.com/carbon-design-system/carbon/tree/a2cee90e7ac2c531ba390be017ba1dcbb110ae21/packages/react/src/components/DataTable)、[官方组件规范](https://www.carbondesignsystem.com/building-blocks/core/components/data-table/guidelines)、[Satellite pictogram 原图](https://github.com/carbon-design-system/carbon/blob/a2cee90e7ac2c531ba390be017ba1dcbb110ae21/packages/pictograms/src/svg/satellite.svg) | 使用 Carbon 组件和样式，Satellite 图符作主题插画。黑色顶栏容纳三个导航入口，白色工作区显示中文表单和数据表；窄屏导航收进菜单。 | IBM Corp.，Apache-2.0；[第三方声明和许可](../frontend/public/licenses/)。 | 本机 catalog、健康检查与两个分页接口 → `/`、`/experiments/new`、`/runs/:id`、`/benchmarks/:id` 的桌面与窄屏实屏 |
| 概览指标与任务索引 | shadcn/ui [`dashboard-01/SectionCards`](https://github.com/shadcn-ui/ui/blob/9c96bbc1bbcc076aa14f7cf55af1da479220f8bf/apps/v4/registry/new-york-v4/blocks/dashboard-01/components/section-cards.tsx) 与[官方实屏](https://ui.shadcn.com/blocks/dashboard)；Grafana [Stat 单值面板](https://grafana.com/docs/grafana/latest/visualizations/panels-visualizations/visualizations/stat/) | 用单值卡显示模型参数的名称、数值和单位。卡片沿用 Carbon 字阶与间距，随屏宽重排。下方按页列出运行和基准实验。 | shadcn MIT（[许可](../frontend/public/licenses/shadcn-MIT.txt)）；Grafana 用于参考单值面板的读法。 | `catalog.assumptions`、`/runs` 和 `/benchmarks` → 首页实屏，与 API 对照 |
| 条目旁的 ⓘ 补充说明 | [Carbon Tooltip：用途、位置与交互](https://carbondesignsystem.com/components/tooltip/usage/)；[WAI-ARIA APG：Tooltip Pattern](https://www.w3.org/WAI/ARIA/apg/patterns/tooltip/)，Keyboard Interaction | 桌面悬停或键盘聚焦 ⓘ 即显示浮窗；指针移入浮窗时保持可见，按 Esc 关闭。浮窗叠在页面上，正文位置保持不变。触屏适配为点按打开、点按关闭。单位、错误、操作要求、样本数和结果留在正文。 | 参考两份交互指南；图标与既有 Carbon 控件同源。 | `catalog`、任务状态、已保存的回放和基准 → 桌面悬停、键盘聚焦与 Esc、触屏点按 |
| 内页标题和回放检查区 | GitHub Primer [`PageHeader`](https://github.com/primer/react/blob/2cd07c3840298950d5d8ae677c88b38cf7594ea0/packages/react/src/PageHeader/PageHeader.tsx)、[有导航和操作的实例](https://primer.style/product/components/page-header/)；Elastic Kibana [Discover 主区、筛选和记录检查器实屏](https://www.elastic.co/docs/explore-analyze/discover/discover-get-started#what-you-see-in-discover) | 页头分列父级位置、标题、说明和操作。回放把筛选与事件放在一起，帧和账本使用独立观察区，时间控件另列。窄屏按阅读顺序排列，控件统一用 Carbon。 | Primer 与 Elastic 仅作界面组织参考。 | 原配置、任务、事件、帧、账本和配对统计 → 详情页、回放与基准筛选，隔离端到端用例 |
| 手机任务和基准索引 | USWDS [v3.14.0 `usa-table--stacked`](https://github.com/uswds/uswds/blob/v3.14.0/packages/usa-table/src/styles/_usa-table.scss)、[响应式表格实例](https://designsystem.digital.gov/components/table/) | 宽屏按列对齐，窄屏把列名移到同一条记录的值旁，先展示场景与状态。科研比较表保留局部横向滚动。 | USWDS 仅作响应式布局参考。 | 同一 API 分页 → 手机可阅读完整 ID、状态、规模、策略数、创建时间 |
| **历史归档** `artifacts/ui-reference-redesign` 及该版报告图 5 | NASA Open MCT [v4.3.1 darkmatter 常量](https://github.com/nasa/openmct/blob/v4.3.1/src/styles/_constants-darkmatter.scss)；[官方界面实例](https://user-images.githubusercontent.com/4215777/203617422-4d912bfc-766f-4074-8324-409d9bbe7c05.png) | 该版使用暗色面板、左侧导航和紧凑表格。 | Apache-2.0；NASA/美国政府版权及改动说明见 [NOTICE](licenses/OpenMCT-NOTICE.txt) 和[许可](licenses/OpenMCT-Apache-2.0.txt)。 | 归档 `manifest.json` → 该版报告插图 |
| `Replay`、`ReplayFrame`、`ReplayTopology`、报告图 5 | NASA [Worldview 实际应用](https://worldview.earthdata.nasa.gov/)（图层/事件、观察区、时间轴）；[官方功能说明](https://www.earthdata.nasa.gov/data/tools/worldview) | 按事件、观察区、时间轴分区。观测对象为记录帧、账本、候选几何和事件；拓扑图按记录帧绘制路径关联，时间控件支持精确定位和窗口回放。 | Worldview 仅作布局参考；不分发其源代码、地图、图像或机构标志。 | `--source-ui` 绑定的成功 run、策略、事件和 smoke → `capture-report.mjs` 实屏，图 5 展示回放帧 |
| `ResultChart` / `resultData.ts`、`api/schemas.py:_COLORS`、`ReplayFrame:Timeline` | Apache ECharts [6.1.0 core 暗色主题](https://github.com/apache/echarts/blob/6.1.0/src/theme/dark.ts)（安装件 `lib/theme/dark.js`），[theme/dark.js](https://github.com/apache/echarts/blob/6.1.0/theme/dark.js) 的分类色 | 绘图区使用内建暗色轴和图例；catalog 按策略注册顺序分配前六个分类色。曲线用不同线型标出桶内最小值与最大值，点型标出事件。 | Apache ECharts，Apache-2.0。 | catalog、原结果表及分桶曲线 → 指标与回放页、`workbench.test.tsx` / `resultData.test.ts` |
| `materials/_report_figures.py` 图 1–4 | Nature Research [figure specifications](https://research-figure-guide.nature.com/figures/preparing-figures-our-specifications/)（labels, axes, colours, editable text）；[scientific illustration author guide](https://www.nature.com/documents/Nature_scientific_illustration_author_guide.pdf) | 坐标轴写明单位，分面加字母，各组用颜色和黑色标签区分。图中文字可编辑，字号按 16.4 cm 中文印刷宽度调整。 | 参考作者规范，图件由本项目绘制。 | 本项目模型与已发布统计行 → `figures/*.svg`、图源 PDF、DOCX、页预览 |
| `materials/_report_figures.py`，图 2–4 | [SciencePlots 2.2.2](https://github.com/garrettj403/SciencePlots/tree/2.2.2/scienceplots/styles)；[实读的已发表图版与改绘取舍](report-edition.md#科学图表) | 种子配对连线、带数值的消融矩阵、执行机制的双指标坐标分别回答三个问题。 | J. Garrett，[MIT](licenses/SciencePlots-MIT.txt)；已发表图版只作阅读参照。 | `paper` / `ablation` 的逐案行、匹配种子、总体差值与区间 → 图 2–4、统计 CSV、`tests/test_materials_figures.py` |
| 报告 §2 图 1 `system-model` | Lai 等，[StarryNet，NSDI 2023，图 3（p. 1315）](https://www.usenix.org/system/files/nsdi23-lai-zeqi.pdf#page=8)；Park 等，[arXiv:2504.04586v2，图 5](https://arxiv.org/html/2504.04586v2#S4.F5) | 固定节点位置，逐格改变连接状态。三格分别显示本项目执行器的准备、确认和恢复过程，并标出双资源扣账。 | 参考论文的分格方式，按项目模型独立绘制。 | 本项目执行器与 §2 公式 → 三格示意、卫星 `x/R` 秒与网关 `x` bit |
| `materials/report.py:_Manuscript`，A4 中文报告、原生表格 | NASA [KSC-DF-107 Rev F](https://standards.nasa.gov/sites/default/files/standards/KSC/F/0/ksc-df-107_rev_f_07082017.pdf)，§3.17、§3.18 | 图表随文，图题在下、表题在上，单位一致。中文 A4 单栏使用三线表，跨页重复表头，每行保持完整。 | 仅参考图表排版规范。 | `load_evidence` 的已核发布及计时附件 → `report.md`、原生 `report.docx`、`report.pdf` 逐页预览与 `render.json` |

还对照了 [Supabase Studio 的多标签编辑与日志详情](https://supabase.com/blog/tabs-dashboard-updates)和 [Vercel Geist Status Dot](https://vercel.com/geist/status-dot)。工作台一次查看一个 run，使用该仿真任务的状态。

字形：随前端分发 [IBM Plex Sans 2.0.0](https://github.com/IBM/plex/tree/2e90fe366fdc27c12682db13e5aa20ded3d90908) 的 Regular / SemiBold Latin1 两份原始 WOFF2，用于拉丁标签和单位；中文使用设备字体。构建保留 [SIL OFL 1.1 原文](../frontend/public/licenses/Plex-OFL-1.1.txt)。

印刷图源：Matplotlib 使用 `svg.fonttype=none`、`pdf.fonttype=42`。Noto CJK 使用 CFF 轮廓，独立图源 PDF 经 Poppler 的 `pdftocairo -pdf -origpagesizes` 重新嵌入字体。用 `pdffonts` 检查 Unicode 映射，`pdftotext` 检查中文和负号，`pdfimages -list` 检查图源中是否有位图。报告内嵌 PNG。

## 研究证据入口

方法论文的版本、获取链接、哈希和分发许可见 [manifest.json](manifest.json) 与 [RIGHTS.txt](RIGHTS.txt)。主实验的协议与统计方向见 [`study.yaml`](../src/paph/resources/configs/benchmarks/study.yaml) 及正式发布的 `artifacts/benchmarks/<profile>/manifest.json`。计时附件分列完整复测、笔记本子集及假设同负载下每次规划提速 2.30 倍的换算。

## 离线仿真实现与核验

以下定位均以本仓库 `c346e9d9391ff4d8ddba3047c626a67a8bfccc78` 为准。PAPH-LEO-Handover-Sim Contributors，2026，[MIT 许可](../LICENSE)允许复制、修改与再分发，副本保留版权及许可全文。下表记录本次改动。

| 位置与来源 | 沿用内容、改动与理由 | 实际输入与验收入口 |
|---|---|---|
| `core/predictor.py:RollingPredictor.forecast`、`baselines/policies.py:PAPHPolicy` | 保留 AR(1)、EWMA、冷启动系数、排队时延和风险合成公式。按窗口批量计算以减少逐步调用，保留末帧截断与输出精度。 | `config/scenarios.yaml` 的验证和测试场景 → `tests/test_core.py` 与 `run_experiments.py:main` 的逐微步轨迹、非计时指标和五组 H/K 计时 |
| `core/planner.py:MarginDPPlanner._filter_candidates`、`solve` | 沿用门限、候选排序、首步排除、增量尾值和逆向递推顺序。按窗口筛选，短候选列表用 Python 数值递推，减少数组标量转换。 | 同一批预测窗口 → `tests/test_core.py`，核对主备序列、代价、窗口存活概率、增量标记与仿真轨迹 |
| `env/orbit.py:build_orbit_trace`；`src/paph/environment/orbit.py:_cache_key`、`_read_cache`、`_write_cache` | 沿用 Walker-Delta 和 SGP4 外推及多终端缓存校验方式。单终端缓存按轨道输入和星历内容核验，原子写入，防止调参后误用旧轨迹。指定 TLE 时检查文件。 | `config/scenarios.yaml`、本地星历与临时 NPZ → `tests/test_orbit_cache.py` |
| `run_experiments.py:main`、`sim_engine.py:SimulationResult` | 对照与消融中的完整 PAPH 使用同一场景、参数和种子。复用该次运行的轨迹、指标和计时，五组预算仍各自实测。 | `config/scenarios.yaml` 测试场景 → 对照表末行、消融表首行及 `realtime_budget.csv` |
| `src/paph/simulation/engine.py:_Runtime.tick`、`src/paph/planning/predictor.py:RollingPredictor.observe` | 每微步仍按结算、观测、触发的顺序推进。仅在触发决策时复制完整队列与资源账本，保留观测接口和决策计时边界。 | `study.yaml` 的 smoke 双终端场景与 `nominal` 场景 → `tests/test_multiuser.py`、`tests/test_forecast.py`，对照事件、轨迹与汇总 |
| `src/paph/planning/paths.py:_Graph.column`、`_rollout`、`_project_fifo` 和 `_GraphPool.for_terminal` | 沿用单次决策内的路径缓存和两级 FIFO。仅当普通业务到期不会切分微步时，允许相同物理模型、状态、动作和关键队列的终端复用只服务关键业务的路径推演。各终端单独计算满足率、提案与资源列。 | `tests/test_paths.py`、`tests/test_coordinated.py`；`study.yaml` 的 demo 校准、nominal 第 30 微步 → `benchmark/scaling.py:_freeze`、`_decision`，逐项比对候选与调度 |
| `src/paph/api/downloads.py:signature`、`_hash` 与 `api/store.py:ResultStore.refresh` | 沿用文件签名和摘要缓存。加入最后修改时间，处理 Windows 上覆盖写入后创建时间与文件大小均未变的情况，避免沿用旧的回放轴标签和校验结果。 | 双终端运行清单的卫星顺序变动、等长改写的配置文件 → `tests/test_store.py` |
