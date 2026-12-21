# PAPH · 面向低轨星地网络的预测切换执行期连续性保障仿真平台

> **选定卫星后，切换和故障恢复会让终端中断多久？**
> PAPH（Predictive Handover for LEO Satellite-Terrestrial Networks）是用 Python 实现的离散时间网络实验，比较预测、规划、确认切换和故障恢复对接入连续性的影响。

**多终端研究报告与工作台**：[阅读 PDF](reports/paired-handover/report.pdf) · [编辑 Word](reports/paired-handover/report.docx) · [图源、配对数据和启动说明](reports/README.md) · [论文与开源设计取舍](references/report-edition.md)。报告研究多个终端争用卫星和网关容量的情形。以下是单终端实验及其 `results/`。

---

## 一、核心思想与系统架构

将未来保障窗口 $H \cdot \Delta t$ 内的不确定性拆解为三类分量，各自匹配对应工程工具：

1. **确定性分量（轨道几何）**：采用 Walker-Delta 低轨星座（或 CelesTrak 真实 TLE + SGP4）离线预计算仰角、斜距、多普勒、剩余可见时长与信关站出口可达性，在线查表摊销。
2. **统计性分量（路径负载与拥塞）**：基于 AR(1) 时间相关外生负载模型，输出期望与随步长增长的不确定度区间 $(\hat{L}, \sigma_L)$、$(\hat{O}, \sigma_O)$，并持续进行 EWMA 滚动残差校准。
3. **随机事件（雨衰 / 遮挡 / 突发硬故障 / 负载尖峰）**：规划器预留安全余量；执行器确认切换，并在异常时重规划或按四级兜底顺序恢复服务。

### 三层代码结构

```text
paph-leo-handover-sim/
├── config/
│   └── scenarios.yaml          # 验证场景(调参)与测试场景(评估)分离配置、AHP 矩阵与参数
├── env/                        # 【数据层 & 物理仿真环境】
│   ├── orbit.py                # Walker-Delta 低轨星座 / CelesTrak SGP4 离线预计算
│   ├── channel_load.py         # AR(1) 动态负载、斜路径雨衰 1/sin(θ)、端到端时延与故障注入器
│   └── traffic.py              # 双优先级业务流（信令/关键数据 vs 普通业务排队兜底）
├── core/                       # 【计算层】
│   ├── predictor.py            # 机制一：统计外推 + 在线 EWMA 滚动偏差校准
│   ├── planner.py              # 机制二：AHP 赋权 + 带余量与机会约束的逆向 DP（同步产出主/备序列）
│   └── monitor.py              # 机制四：在线偏差/异常监控 + 周期/软/硬触发增量重规划
├── exec_layer/                 # 【执行层】
│   ├── handover_fsm.py         # 机制三：Make-before-break 确认式切换状态机（先确认、后释放、失败回退）
│   └── fallback.py             # 四级兜底阶梯（L1 主序列 → L2 备份候选 → L3 保持当前星 → L4 业务降级）
├── baselines/
│   └── policies.py             # 最强信号 / 最长可见 / 接入加权 / PAPH（含消融开关）
├── scripts/
│   └── fetch_tle.py            # 可选：一键下载 CelesTrak 公开 Starlink TLE 星历
├── tests/
│   └── test_core.py            # 核心算法与状态机单元测试
├── sim_engine.py               # 双时间尺度（微步长 δt = 0.5 s，规划周期 Δt = 5 s）主仿真引擎
├── run_experiments.py          # 一键运行全部对比/消融/实时性/敏感性实验并生成图表
└── results/                    # 导出的 CSV 数据表与 5 张高清分析图表
```

---

## 二、快速开始

### 1. 环境准备（Python 3.10+）

```bash
pip install -r requirements.txt
```

### 2. 运行单元测试

单终端核心测试：

```bash
python -m unittest discover -s tests -p "test_core.py" -v
python -m unittest discover -s tests -p "test_orbit_cache.py" -v
```

多终端工作台测试（需按 `reports/README.md` 执行 `uv sync` 安装依赖）：

```bash
uv run pytest
```

### 3. 一键复现全部仿真实验与图表

```bash
python run_experiments.py
```

运行完成后，结果表格输出在 `results/*.csv`，高清图表输出在 `results/figures/*.png`。

对照表和消融表中的完整 PAPH 共用一次仿真及其计时。实时性预算表的五组 H、K 分别运行。比较本机耗时前，先运行一次生成轨道缓存，后续使用相同配置重复计时。单次规划耗时包含更新与预测、候选筛选和动态规划。预算占比按最大规划耗时加规划时刻的平均模拟信令开销，再除以规划周期计算。

单终端轨道缓存位于 `data/precomputed_trace_*.npz`。轨道输入、星历内容或相关依赖版本变化时，程序自动重建缓存。旧格式或校验失败的缓存也会重建。本地缓存采用免压缩格式，磁盘占用会增加。

### 4. （可选）切换为 CelesTrak 真实 Starlink TLE 星历回放

默认 Walker-Delta 星座含 864 颗卫星，高度 550 km，轨道倾角 53°，可离线运行。使用 Starlink 的公开轨道根数时：

```bash
pip install sgp4
python scripts/fetch_tle.py
```

然后在 `config/scenarios.yaml` 中将 `constellation.mode` 修改为 `"tle"`，从仓库根目录重新运行 `python run_experiments.py`。找不到星历时程序会停止。请检查 `constellation.tle_path` 指向的文件，或将模式改回 `"synthetic"` 使用内置星座。

---

## 三、测试场景仿真结果摘要

验证场景（`seed=101`，轨道偏移 0 s）用于标定参数。测试场景（`seed=2026`，轨道偏移 1850 s）注入 19 个雨衰、负载尖峰和硬故障事件，并加入系统性预测漂移。AHP 权重为 $(\alpha, \beta, \gamma, \delta) = (0.249, 0.136, 0.171, 0.444)$，一致性比率 $\text{CR} = 0.0023 < 0.10$。

### 1. 基线策略对比（测试场景 · 900 s）

| 策略 | 实际中断占比 $O$ (%) | 最长单次中断 (s) | 总切换次数 | 平均端到端时延 $D$ (ms) | 关键信令丢包率 (%) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Strongest-Signal（最强信号） | 5.67 | 23.50 | 14 | 34.72 | 5.67 |
| Max-Visible（最长可见） | 7.06 | 31.50 | 4 | 37.66 | 7.06 |
| Weighted-Myopic（接入加权） | 2.67 | 4.50 | 9 | 26.53 | 2.67 |
| **PAPH（本方案）** | **0.28** | **0.54** | **16** | **26.54** | **0.17** |

![基线对比](results/figures/fig1_baseline_comparison.png)

### 2. 消融实验拆账（验证各执行期机制的独立贡献）

| 变体 | 实际中断占比 $O$ (%) | 最长单次中断 (s) | 平均时延 (ms) | 事件触发次数 | 确认回退次数 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **PAPH 完整方案** | **0.28** | **0.54** | **26.54** | 4 | 0 |
| 消融 A：去余量 (`use_margin=False`) | 0.50 | 1.00 | 25.74 | 10 | 4 |
| 消融 B：去确认式切换 (`use_mbb=False`) | 0.94 | 0.50 | 26.51 | 4 | 0 |
| 消融 C：去触发重规划 (`use_event_trigger=False`) | 0.51 | 1.03 | 26.48 | 0 | 0 |

- **去余量**：平均时延降低 0.80 ms，中断占比从 0.28% 升至 0.50%，最长单次中断从 0.54 s 增至 1.00 s，触发重规划从 4 次增至 10 次，出现 4 次确认回退。
- **去确认式切换**：改为先断后连，中断占比从 0.28% 升至 0.94%，关键信令丢包率从 0.17% 升至 0.89%。
- **去触发重规划**：发生故障后等到下一个 5 s 规划周期再选路径，中断占比从 0.28% 升至 0.51%，最长单次中断从 0.54 s 增至 1.03 s。

![消融实验](results/figures/fig2_ablation_study.png)

### 3. 执行期闭环回放与实时性预算验证

- **闭环回放**：在这组注入事件下，最强信号策略的最长单次中断为 23.50 s，PAPH 为 0.54 s。
- **实时性预算**：在 $H=30, K=10$ 下，每次滚动规划的纯计算时间平均为 **0.77 ms**，最大为 **1.52 ms**；含模型信令开销的预算占比为规划周期（5000 ms）的 **0.08%**。

![执行期闭环回放](results/figures/fig3_execution_timeline.png)

![实时性预算验证](results/figures/fig4_realtime_budget.png)

---

## 四、模型假设与适用范围

1. **故障恢复**：所有可见星同时受遮挡或服务星发生硬故障时，检测与接管约需 0.5–1.0 s。
2. **路径选择**：仰角门限和风险余量会排除部分低仰角、低预测时延的路径。
3. **冷启动**：新进入视野的卫星使用全局偏差先验和膨胀的不确定度 $\sigma$，随后按观测更新。
4. **负载**：单终端的接入决策使用外生负载序列。
