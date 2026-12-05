# 研究报告：参考来源与取舍

以下按用途登记文稿版式、科学图表和领域研究的出处。报告随附的来源清单给出统计表和回放截图的位置。

## 阅读与出版

| 第一方出处与定位 | 沿用的做法 | 在报告中的用法 |
|---|---|---|
| [IBM Carbon · Typography / Style strategies](https://www.carbondesignsystem.com/building-blocks/foundations/typography/style-strategies)，Productive / Expressive use cases；[固定实现](https://github.com/carbon-design-system/carbon/tree/a2cee90e7ac2c531ba390be017ba1dcbb110ae21/packages/type) | 首页大标题和紧凑的页内字阶 | A4 首页突出研究问题；页内用小标题、标签和单一蓝色，中文用本机字体 |
| [Open Journals / JOSS · Paper format](https://joss.readthedocs.io/en/latest/paper.html#what-should-my-paper-contain)，Summary、Statement of need、State of the field | 先说明研究问题和现有工作 | 在介绍实现前，交代六个选择器比较什么、适用于何种模型 |
| [Quarto Manuscripts · Overview](https://quarto.org/docs/manuscripts/)、[Figures · Alternative text](https://quarto.org/docs/authoring/figures.html#alt-text) | 多种阅读版本共用文稿，图件提供编号和替代说明 | 用现有 python-docx 流程生成可编辑报告，随附图源 |
| [Simon Fear · *Publication quality tables in LaTeX* v1.61803398](https://texdoc.org/serve/booktabs/0)，§2 The layout of formal tables | 单位写入表头或字段名，空缺和零分别标注 | 用原生三线表支持中文换行和跨页重复表头 |
| [NASA KSC-DF-107 Rev F](https://standards.nasa.gov/sites/default/files/standards/KSC/F/0/ksc-df-107_rev_f_07082017.pdf)，§§3.17–3.18 | 表题在上、图题在下 | 编号图表紧随解释它们的段落 |
| [ACM · Artifact Review and Badging v1.1](https://www.acm.org/publications/policies/artifact-review-and-badging-current)，Artifacts Available、Evaluated、Results Validated | 区分产物的获取和验证方式 | 读本列出随附 CSV、图源及文件校验方法；逐案重算指标使用原离线包中的轨迹 |

## 科学图表

| 第一方出处与定位 | 对应的图件与取舍 |
|---|---|
| [Nature Research Figure Guide · Specifications](https://research-figure-guide.nature.com/figures/preparing-figures-our-specifications/)，axes / editable text；[科学插图指南](https://www.nature.com/documents/Nature_scientific_illustration_author_guide.pdf) | 图 1–4：在最终印刷尺寸下检查文字、物理单位和分面标签，提供可编辑矢量图源。 |
| [SciencePlots v2.2.2 · styles](https://github.com/garrettj403/SciencePlots/tree/2.2.2/scienceplots/styles)，`science` / `nature` / `no-latex` | 沿用局部 Matplotlib 印刷样式；为 A4 中文字级与工作台强调色作适配。已使用的参数按 [MIT](licenses/SciencePlots-MIT.txt) 保留署名。 |
| [Rougier、Droettboom、Bourne，PLOS Comput Biol 2014](https://doi.org/10.1371/journal.pcbi.1003833)，Rules 3、4、6、7、8 | 每幅单栏图突出一组对照，图注说明读数和比较方向。 |
| [Cumming、Fidler、Vaux，J Cell Biol 2007](https://pmc.ncbi.nlm.nih.gov/articles/PMC2064100/)，表 1；[Ho 等，Nature Methods 2019](https://doi.org/10.1038/s41592-019-0470-3)，图 1c–e | 明示独立重复单位、效应和区间：报告保留发布的逐指标 95% 配对 bootstrap CI 和分母。 |
| [Lai 等，StarryNet，NSDI 2023，图 3](https://www.usenix.org/system/files/nsdi23-lai-zeqi.pdf#page=8) | 图 1：同一拓扑在两个时隙切换关联。本文重画为三个同视角快照，把资源预留、确认中断与恢复服务分开。 |
| [Weissgerber 等，PLOS Biology 2015，图 2B–D](https://doi.org/10.1371/journal.pbio.1002128.g002) | 图 2：每条线只连接同一个外生种子的两个观测。两臂各在种子内按场景等权；冻结基线与另外四个比较对象分别列出。 |
| [Gehlenborg 与 Wong，Nature Methods 2012，图 1](https://www.nature.com/articles/nmeth.1902#Fig1) | 图 3：固定行列对齐的消融矩阵。保留种子顺序，以正负号和带符号的数值标明方向；零为中性色，缺失单独标记。 |
| [PLOS ONE 2016，双指标差值平面，图 1](https://doi.org/10.1371/journal.pone.0165389.g001) | 图 4：横纵坐标分别表示六个选择器在两个指标上的 MBB − BBM 差值。每个选择器的两条区间线分别对应各指标的配对区间。 |
| [W3C WCAG 2.2 · Understanding 1.4.1](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html)，Use of Color | 冻结基线、资源阶段和判定结果除用颜色区分，还用文字、线型或点形标记。 |

## 同领域研究的对象与方法

| 论文及可定位入口 | 研究对象与方法 | 本文的对应问题 |
|---|---|---|
| Kassing 等，[Hypatia · IMC 2020](https://doi.org/10.1145/3419394.3423635)，§1、Fig. 1；[作者版](https://bdebopam.github.io/papers/imc2020-hypatia.pdf)、[开源实现](https://github.com/snkas/hypatia) | 用轨道与公开设计构造卫星网络，进行包级仿真 | 按流量核算每次交付占用的卫星接入时间与网关 bit 预算 |
| Lai 等，[StarryNet · NSDI 2023](https://www.usenix.org/conference/nsdi23/presentation/lai-zeqi)，摘要，pp. 1309–1324 | 构建数据驱动的轻量网络仿真环境（emulation） | 在离散时间模型中比较接入确认、资源预留和服务恢复 |
| Basak 等，[LEOCraft · USENIX ATC 2025](https://www.usenix.org/conference/atc25/presentation/basak)，摘要，pp. 789–813 | 设计并比较星座轨迹与拓扑 | 固定几何条件，比较各选择器的交付与关键业务损失 |
| Fadaei 等，[LEOScope · ACM SIGCOMM CCR 55(2), 2025](https://doi.org/10.1145/3750832.3750835)，[出版商登记摘要](https://api.crossref.org/works/10.1145/3750832.3750835)，pp. 13–21 | 在志愿节点上测量真实网络 | 用冻结 TLE 在两个时窗内传播轨道，按模型生成业务、天气与链路条件 |

算法关系见[文献清单](manifest.json)：[PreHO v1](https://arxiv.org/abs/2603.07987v1)、[Park 等 v2](https://arxiv.org/abs/2504.04586v2)、[容量感知多 UE 切换 v3](https://arxiv.org/abs/2605.02416v3)、[MCS-B&P v1](https://arxiv.org/abs/2611.29129v1)。清单登记所用方法、原文页码、哈希及再分发条件。本页新增参照的分发范围为书目、固定链接与本项目撰写的中文对照。

报告图 1–4 可对照模型说明、`paper` 和 `ablation` 的统计记录及各图 SVG/PDF；图 5 对应已保存的回放帧。`scaling`、`tle` 清单分别提供扩展性与轨道快照实验的数据。计时附件分列完整复测、笔记本 18 案例子集，以及假设同负载下每次规划提速 2.30 倍的换算。版式核对使用可编辑 DOCX 表格和 PDF 逐页预览。
