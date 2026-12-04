# 研究报告：参考来源与取舍

这份登记区分三件事：版式参考决定**怎样读**，领域文献解释**研究对象有何不同**，本项目的冻结发布才决定**数值与结论**。正文不把工程设计指南混进算法文献，也不把别人的实验算作自己的验证。

## 阅读与出版

| 第一方出处与定位 | 用在哪里、为什么 | 不采用什么 |
|---|---|---|
| [IBM Carbon · Typography / Style strategies](https://www.carbondesignsystem.com/building-blocks/foundations/typography/style-strategies)，Productive / Expressive use cases；[固定实现](https://github.com/carbon-design-system/carbon/tree/a2cee90e7ac2c531ba390be017ba1dcbb110ae21/packages/type) | 首页用编辑性大标题，页内用紧凑的小标题、标签、分隔与单一蓝色；和工作台是同一家族 | 不复制网站、商标或字体；A4 没有导航栏或互动按钮，正文用本机中文字体 |
| [Open Journals / JOSS · Paper format](https://joss.readthedocs.io/en/latest/paper.html#what-should-my-paper-contain)，Summary、Statement of need、State of the field | 先说要解决的问题、比较对象和适用范围，再讲实现；让读者可以先判断本文能回答什么 | 不是 JOSS 投稿，不借期刊身份或虚构作者、DOI |
| [Quarto Manuscripts · Overview](https://quarto.org/docs/manuscripts/)、[Figures · Alternative text](https://quarto.org/docs/authoring/figures.html#alt-text) | 一份文稿形成可阅读和可编辑的不同版本；图件有编号、替代说明和可访问的原始图源 | 保留已有 python-docx 流程，不引入 Quarto、LaTeX 或在线渲染 |
| [Simon Fear · *Publication quality tables in LaTeX* v1.61803398](https://texdoc.org/serve/booktabs/0)，§2 The layout of formal tables | 原生表格不加竖线；在表头或字段名交代单位；空缺和零分别表达 | 不引入 TeX；为中文换行与跨页重复表头作适配 |
| [NASA KSC-DF-107 Rev F](https://standards.nasa.gov/sites/default/files/standards/KSC/F/0/ksc-df-107_rev_f_07082017.pdf)，§§3.17–3.18 | 表题在上、图题在下；图和表就近解释，保留正式图表编号 | 不复制封面、图例或机构标识，不声称 NASA 认证 |
| [ACM · Artifact Review and Badging v1.1](https://www.acm.org/publications/policies/artifact-review-and-badging-current)，Artifacts Available、Evaluated、Results Validated | 分开说明本次提交可直接阅读/核对的产物、原离线包才有的轨迹以及没做的复测 | 不授予徽章，不把文件哈希或冒烟用例写成独立结果复现 |

## 科学图表

| 第一方出处与定位 | 对应的图件与取舍 |
|---|---|
| [Nature Research Figure Guide · Specifications](https://research-figure-guide.nature.com/figures/preparing-figures-our-specifications/)，axes / editable text；[科学插图指南](https://www.nature.com/documents/Nature_scientific_illustration_author_guide.pdf) | 图 1–4：最终版面检查文字、物理单位、分面标签与矢量输出；不复制出版商的范例。 |
| [SciencePlots v2.2.2 · styles](https://github.com/garrettj403/SciencePlots/tree/2.2.2/scienceplots/styles)，`science` / `nature` / `no-latex` | 沿用局部 Matplotlib 印刷样式；为 A4 中文字级与工作台强调色作适配。已使用的参数按 [MIT](licenses/SciencePlots-MIT.txt) 保留署名。 |
| [Rougier、Droettboom、Bourne，PLOS Comput Biol 2014](https://doi.org/10.1371/journal.pcbi.1003833)，Rules 3、4、6、7、8 | 单栏印刷只突出必要对照，图注讲清怎么读；不让装饰、彩色背景或形似真实轨道的插画抢占信息。 |
| [Cumming、Fidler、Vaux，J Cell Biol 2007](https://pmc.ncbi.nlm.nih.gov/articles/PMC2064100/)，表 1；[Ho 等，Nature Methods 2019](https://doi.org/10.1038/s41592-019-0470-3)，图 1c–e | 明示独立重复单位、效应和区间：报告保留发布的逐指标 95% 配对 bootstrap CI 和分母。 |
| [Lai 等，StarryNet，NSDI 2023，图 3](https://www.usenix.org/system/files/nsdi23-lai-zeqi.pdf#page=8) | 图 1：同一拓扑在两个时隙切换关联。本文重画为三个同视角快照，把资源预留、确认中断与恢复服务分开。 |
| [Weissgerber 等，PLOS Biology 2015，图 2B–D](https://doi.org/10.1371/journal.pbio.1002128.g002) | 图 2：每条线只连接同一个外生种子的两个观测。两臂各在种子内按场景等权；冻结基线与另外四个比较对象分别列出。 |
| [Gehlenborg 与 Wong，Nature Methods 2012，图 1](https://www.nature.com/articles/nmeth.1902#Fig1) | 图 3：固定行列对齐的消融矩阵。保留种子顺序，以正负号和带符号的数值标明方向；零为中性色，缺失单独标记。 |
| [PLOS ONE 2016，双指标差值平面，图 1](https://doi.org/10.1371/journal.pone.0165389.g001) | 图 4：在一对零轴上同时读两个指标的方向。本文画六个选择器的 MBB − BBM；分别给出两个指标的配对区间，未估计联合椭圆。 |
| [W3C WCAG 2.2 · Understanding 1.4.1](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html)，Use of Color | 冻结基线、资源阶段及判定必须脱离蓝色也读得懂；文字、线型或点形再编码。不宣称对印刷品作 Web 合规认证。 |

## 同领域参照：有相近的问题，不共享性能结论

| 论文及可定位入口 | 用来区分什么 | 不移植什么 |
|---|---|---|
| Kassing 等，[Hypatia · IMC 2020](https://doi.org/10.1145/3419394.3423635)，§1、Fig. 1；[作者版](https://bdebopam.github.io/papers/imc2020-hypatia.pdf)、[开源实现](https://github.com/snkas/hypatia) | 从轨道与公开设计做包级仿真，区别于本文的流量、接入/馈电双预算 | 不把 ns-3、星间路由或端到端 RTT 结果当成本项目做过的实验 |
| Lai 等，[StarryNet · NSDI 2023](https://www.usenix.org/conference/nsdi23/presentation/lai-zeqi)，摘要，pp. 1309–1324 | 数据驱动的轻量网络仿真环境（emulation）区别于本项目的离散时间模型 | 不声称 PAPH 运行了真实网络栈或该试验环境 |
| Basak 等，[LEOCraft · USENIX ATC 2025](https://www.usenix.org/conference/atc25/presentation/basak)，摘要，pp. 789–813 | 设计、比较星座轨迹与拓扑，不等同于在固定几何下比较服务策略 | 不引用其加速比或规模作为本项目基线 |
| Fadaei 等，[LEOScope · ACM SIGCOMM CCR 55(2), 2025](https://doi.org/10.1145/3750832.3750835)，[出版商登记摘要](https://api.crossref.org/works/10.1145/3750832.3750835)，pp. 13–21 | 志愿节点上的真实网络测量与本项目的模拟业务、天气、链路假设不同 | 不搬用测量数据，不把两个冻结 TLE 时窗写成运营商观测 |

以上领域对照之外，算法关系仍采用[原四项固定文献](manifest.json)：[PreHO v1](https://arxiv.org/abs/2603.07987v1)、[Park 等 v2](https://arxiv.org/abs/2504.04586v2)、[容量感知多 UE 切换 v3](https://arxiv.org/abs/2605.02416v3)、[MCS-B&P v1](https://arxiv.org/abs/2611.29129v1)。算法出处、页面、哈希和再分发条件不因排版改变。新增参照只用书目、固定链接和原创中文说明，不再分发论文 PDF、截图或模板。

验收以报告图 1–5、可编辑 DOCX 表格、PDF 逐页预览、各图 SVG/PDF、`paper`/`ablation`/`scaling`/`tle` 清单和计时附件为准。完整版、18 案例子集与 2.30 倍条件换算分别陈述；界面截图不能验证科研结果。
