# 多终端容量竞争下的星地切换｜讲稿

时间安排：主讲 720 秒；演示 420 秒；提问 480 秒；缓冲 120 秒。

## 01　多终端争用同一出口时，谁该换星？

预计 40 秒｜0:00–0:40

请看右边的两条路。两名终端各自连上一颗卫星，数据却都要经过同一个网关。如果出口已经满载，谁该换一条路？我们关心的是，一组终端共同选路时，能否提高服务最差的一批用户的满足率，同时把关键业务损失控制在预定范围内。先看一个可以手算的例子，再看配对实验。

证据：src/paph/resources/configs/benchmarks/study.yaml / paper；模型：src/paph/simulation/types.py

## 02　一次交付要用多少接入时间和馈电容量？

预计 60 秒｜0:40–1:40

沿这条路径看，上行先占卫星的无线时间：传同样多的数据，速率越低，占用越久。接下来，卫星通过直连馈电链路把数据送到地面。网关按比特记账，多颗卫星会争用同一个出口。每次交付都要同时满足这两项预算。轨道决定几何可见窗口；队列、雨衰和故障按仿真时钟更新。站点、带宽和需求由实验设定。

证据：src/paph/environment/orbit.py；src/paph/execution/scheduler.py；src/paph/resources/configs/base.yaml

## 03　已有工作分别处理了哪些耦合？

预计 90 秒｜1:40–3:10

看表中四篇论文各自解决了什么问题：策略能观测哪些信息，能选择哪些动作，带宽约束在哪里生效？按固定版本逐行看：

preho：PreHO 交替更新用户关联：固定其他终端的选择，用动态规划回溯一个终端的跨时隙关联序列，再换下一个终端。（User Association；Algorithm 2，原文 PDF 第 8–9 页）
park：面向共享卫星吞吐量的视频用户，Joint RL (L+) 用所有用户的状态训练集中式评价网络，推理时每个用户仅按本地状态选择卫星和视频码率。（§IV-C.3，Multi-user RL with Centralized Training and Distributed Inference，图 5，原文 PDF 第 5 页）
capacity：Dueling DDQN 在每个时隙按随机排列逐个处理终端，立即更新共享卫星占用并屏蔽不可行的新关联；保持已有连接不再占用新名额。（§IV-A，Capacity-Aware MDP Formulation，原文 PDF 第 3 页）
mcs：MCS-B&P 用动态规划给各用户轨迹定价，把每个用户最低约化成本的轨迹强制纳入受限主问题，学习策略另选一批候选列。（§VI，Forced-Optimal-Column Rule，式 (25) 与 Algorithm 2，原文 PDF 第 12 页）

本研究在共同执行器中记录两种资源、准备期的重叠占用、关键业务和长期欠账。点预测协同与风险感知协同使用相同的候选路径和优化器；比较这两种策略，可以看出在同一种协调方式下改用保守预算的效果。

证据：references/manifest.json：preho:v1（User Association；Algorithm 2，原文 PDF 第 8–9 页）；park:v2（§IV-C.3，Multi-user RL with Centralized Training and Distributed Inference，图 5，原文 PDF 第 5 页）；capacity:v3（§IV-A，Capacity-Aware MDP Formulation，原文 PDF 第 3 页）；mcs:v1（§VI，Forced-Optimal-Column Rule，式 (25) 与 Algorithm 2，原文 PDF 第 12 页）

## 04　一条绕行路径能解开两人的冲突

预计 75 秒｜3:10–4:25

上方终端只有路径 A，下方终端可以选 A 或 B。在这个确定性反例中，每人一秒内需要零点六秒的卫星时间和六十四千比特的网关资源。扣除背景占用后，A 只剩零点八秒，出口只能发送一百千比特。两人都选 A，两项预算都会超。让下方终端走 B，就给上方终端留下了唯一可走的路。不过，从一种可行分配切换到另一种时，还要为准备期间的旧服务和新预留留出容量。

证据：tests/test_coordinated.py::test_restricted_milp_matches_exhaustive_three_level_oracle；同文件 test_mbb_swap_rejects_overlap_even_when_new_steady_state_fits

## 05　一次切换怎样从提案走到交付？

预计 75 秒｜4:25–5:40

把时钟停在一次决策边界。先公开本拍的物理状态和到达量，结算到期的确认，再让各个选择器读取同一种快照，提出目标卫星、网关和请求档位。准入器先处理取消和释放，再检查新目标能否满足关键业务的容量底线。看下方时间轴：准备期间，旧路径继续服务，目标准备占用预留容量。确认时物理条件和容量仍可行，目标才转为活动路径。队列到期、中断结束各自在对应时刻结算。各策略共用的调度器先服务关键业务，再分配普通业务。

证据：src/paph/simulation/engine.py；src/paph/execution/admission.py；src/paph/execution/handover.py

## 06　每人选一条路径，只执行第一步

预计 90 秒｜5:40–7:10

可以把一条候选列理解成一个短期承诺：未来每段时间去哪里，申请全速还是只要关键档，什么时候会因确认而不能送达。沿预测窗口为每个终端保留若干这样的列，包括彻底释放资源的列。把若干终端放在一起，每人只能选一列；同一时间段的卫星占用和网关占用分别求和，各自不能超过预算。优化分三级：先保关键交付，再抬高有需求用户里最低的累计满足率，最后用剩余资源交付普通业务，并考虑欠账和路径代价。所以有个用户完全不可达时，第三层依然有事可做。

我们从三十二条联合样本的经验分位数确定风险预算。同一区域的衰减在一次抽样中共同出现。优化范围是预测窗口内保留的候选列；后级求解若未给出可核验的整数解，就沿用前一级的可行解。每次只执行首步，等到新的观测再规划。

证据：src/paph/planning/paths.py；src/paph/planning/coordinated.py；paper/calibration/selection.json SHA-256 5a75069e2a74444aa6be9f6a8a9d77d7278d1ace731f5b08894362f5ed44f731

## 07　比较对象和统计单位都先固定

预计 60 秒｜7:10–8:10

验证种子用于选择参数和最强基线，另一组种子用于生成预测创新库。本次冻结的对照是独立规划，风险规划参数为H=12、K=4、q=0.8。测试覆盖轻载、热点、业务拥塞、共同雨衰和共享网关限流。每个实例的六种策略共享轨道、天气、故障和到达，各自维护队列和资源占用。独立重复单位是测试种子：先在同一种子内取五个场景的等权差，再按种子配对重抽样。

证据：src/paph/resources/configs/benchmarks/study.yaml；paper/8387f738-8fd9-48ff-9422-f57abf415b56；manifest SHA-256 007feae7bfea16a6b1c61a9d8d54e2863b4cf18cafcf3fb867312dde685dae96；selection.json：strongest_baseline 与 policies

## 08　首次云端实测 4/5 项达标

预计 90 秒｜8:10–9:40

左图每个点表示风险感知协同减去独立规划的配对差，单位是百分点；竖线是配对百分位自助区间。p10 差为正有利，关键损失差为负有利。p10 满足率的配对差为17.43个百分点，95%区间[13.88, 21.11]，有效种子数10/10；关键损失的配对差为0.03861个百分点，95%区间[-0.02439, 0.09557]，有效种子数10/10。关键损失的非劣容忍量为零点一个百分点；关键损失的严格改善条件未满足。

右表列出首次云端主实验各项观测值与门槛：p10 下界为13.88个百分点，通过；关键损失上界为0.09557个百分点，通过；吞吐相对下界为26.01%，通过；时延相对上界为-3.153%，通过；规划 p95为11.14s，超时。吞吐和时延看相对差的区间端点，计算开销看全部研究决策中预测加选择耗时的第九十五百分位。相对差的分母为零或配对不齐时，该项不可判定。

证据：paper/8387f738-8fd9-48ff-9422-f57abf415b56；manifest SHA-256 007feae7bfea16a6b1c61a9d8d54e2863b4cf18cafcf3fb867312dde685dae96；summary_artifacts.summary → statistics[overall, main, risk_aware_mpc − paph_independent]；gates.criteria

## 09　消融、开销与轨道外推要分开读

预计 90 秒｜9:40–11:10

左图是在热点与共同雨衰两个预定场景中的配对差，方向为去掉一项机制的版本减去完整版本。三项消融使用相同的执行账本。中位预算的配对差为5.584个百分点，95%区间[1.342, 9.005]，有效种子数5/5；去公平项的配对差为-11.38个百分点，95%区间[-13.22, -9.38]，有效种子数5/5；去重叠项的配对差为0.345个百分点，95%区间[-0.2558, 0.82]，有效种子数5/5。

优化版新云端完整 50 个案例的规划 p95 为 11.30 秒。笔记本实测 18 个案例，p95 为 5.30 秒。

规划时限（条件估算）：通过<sup>*</sup>

\* 换算后：假定同一完整负载下每次规划均提速 2.30 倍，云端实测 p95 11.30 s ÷ 2.30 = 4.91 s（门槛 < 5 s）。

再看失败记录：热点种子 3001 的风险策略记录了 0 次确认失败、0 次容量拒绝、0 次求解回退。附加实验沿用冻结对照，轨道取自固定 TLE 的两个时段，天气、流量、容量和接入规则由模型设定。t₀的配对差为26.72个百分点，95%区间[23.68, 29.95]，有效种子数5/5；t₀ + 90 min的配对差为26.22个百分点，95%区间[22.83, 30.58]，有效种子数5/5。

证据：ablation/0d75c631-7e04-421f-9339-22ef61208821；manifest SHA-256 3c83f310fd09882cc2e82fa8ab67ce40632409697f24fe11f43e5a9be6194a7b（reference 与三个规划变体）；scaling/a93ca4cf-9b47-4ba8-9b68-13fad5a562be；manifest SHA-256 68577a7f5083772f73f28f75f1b1e388221ff16510480d6a8fffbd62ce36b43c（decision_ms, U=8/64, H=6, K=4）；tle/410efaa6-14c1-48a3-8938-f421987bb50e；manifest SHA-256 43493dd966b9e459e6d5fc6af9e76b603d0ce3a30f419bf6539003e61be31069（phase_0, phase_5400）；paper/cases/hotspot-3001-main/policies/risk_aware_mpc/summary.json；完整复测 artifacts/benchmarks/paper-v3-westb-20261204T011108Z/manifest.json（SHA-256 8b95a5bb636d9ab6bd712f0a46d6023d14634f3c606b5f634a433a6cc2226405）；笔记本断点 artifacts/local-jobs/paper-v3/pauses/20261203T235918Z/checkpoints/context.json（SHA-256 013618df9aba95b9229854bab8cef718b6ba5f263e132cc1c0bfdf2446591e54）

## 10　当前遥测模型下，首次云端实测 4/5 项达标

预计 50 秒｜11:10–12:00

回到开头的问题。一名终端换星，会改变其他终端可用的容量；即使迁移后的分配可行，准备期也可能因为缺少预留容量而失败。本实验假定控制器即时观测到冻结卫星集合的全部当前背景状态。在这个条件下，首次云端实测 4/5 项达标。接下来看工作台上的一次任务，沿回放找出提案、预留和确认的时刻。

证据：paper/8387f738-8fd9-48ff-9422-f57abf415b56；manifest SHA-256 007feae7bfea16a6b1c61a9d8d54e2863b4cf18cafcf3fb867312dde685dae96；ui/manifest.json：replay_1440，SHA-256 0755bd11374a8035e00fb1f2eb2c78d1a312a19b4984eb7b2e800789c5019fa6；run 815e889e-0660-4c57-90e8-1bd2b5e0a298，policy strongest_signal

## 11　能证明什么：守恒与有限列最优

问答备用

问：先连后断占用哪些资源？答：旧链路仍在发送，准备中的目标已经占用关键资源。只换网关时，无线时间记一次，两个出口分别记账。按确认和中断边界切开时间段，就能核对实际交付。对每类队列，生成量等于已送达、丢弃和结尾待送三者之和。单向时延统计已交付数据，含排队等待。

问：怎样检验优化结果？答：在有限小图上穷举候选列，可以逐级核对双容量约束下的三个目标，并定位剪枝造成的差距。问：怎样考察用户间的公平性？答：第二阶段在保留的候选列内提高预测最低满足率。实际服务看测试集上的 p10、最差用户满足率和关键损失。

证据：tests/test_coordinated.py::test_restricted_milp_matches_exhaustive_three_level_oracle；src/paph/environment/traffic.py；src/paph/execution/scheduler.py

## 12　哪些场景的配对差最大？

问答备用

问：怎样读分场景的结果？答：下表是探索性绝对差，方括号内为配对 95% 区间，单位均为百分点：均匀轻载：p10 差 20.12  [15.93, 24.54]，损失差 0.02884  [-0.03956, 0.08912]；站点热点：p10 差 14.87  [10.73, 19.22]，损失差 0.06171  [-0.02598, 0.1448]；业务拥塞：p10 差 15.58  [12.12, 19.18]，损失差 0.008867  [-0.03861, 0.05921]；共同雨衰：p10 差 19.53  [16.36, 23.01]，损失差 0.05344  [-0.007704, 0.1115]；网关限流：p10 差 17.04  [13.52, 20.61]，损失差 0.04017  [-0.02979, 0.09903]。满足率先按有需求用户各自的生成量归一化，再取 p10；关键损失以关键到达量为分母。结束时仍待交付的业务记为 pending。总体判定使用冻结的对照、种子和门槛。执行方式的独立配对结果为：执行 MBB 相对 BBM的配对差为21.96个百分点，95%区间[8.883, 29.22]，有效种子数3/3。

证据：paper/8387f738-8fd9-48ff-9422-f57abf415b56；manifest SHA-256 007feae7bfea16a6b1c61a9d8d54e2863b4cf18cafcf3fb867312dde685dae96 / statistics：scope=scenario；ablation/0d75c631-7e04-421f-9339-22ef61208821；manifest SHA-256 3c83f310fd09882cc2e82fa8ab67ce40632409697f24fe11f43e5a9be6194a7b：execution_mbb − execution_bbm；src/paph/benchmark/statistics.py

## 13　用同一份清单区分核验与重新求解

问答备用

问：换一台机器如何核对这些数？答：先核对包内 SHA256SUMS 和冻结的选择、校准、TLE 身份，再读取四个 benchmark 清单中登记的摘要。replay --verify 从保存的轨迹重算指标；--rerun 重新构造世界并执行策略。交互模式按墙钟限时，重新求解时整数解可能变化。Python 3.13.14；SciPy 1.18.1；数值代码 4d9705798eda64a849e18d1580b06513b02751e48e05cbdcad1c4611a4f61af4；选择 5a75069e2a74444aa6be9f6a8a9d77d7278d1ace731f5b08894362f5ed44f731；校准 8fca8edb015634b38c042643f7bfd3467cdaefb164b88e10b37557e9d56a4441；TLE 原文 7a6cb0784ab95ec9a39ac625e261ce07884c1cb487be6dd757d00bb6ef4aa4c4，选中集 4ebc4dce92d50b0a63fbc692fa1462378d3b444a68b9126ce03d81ae905cf296。投影时使用 Noto Serif CJK SC 与 Noto Sans CJK SC；缺字体时可打开同源 PDF。

证据：paper/8387f738-8fd9-48ff-9422-f57abf415b56；manifest SHA-256 007feae7bfea16a6b1c61a9d8d54e2863b4cf18cafcf3fb867312dde685dae96；tle/410efaa6-14c1-48a3-8938-f421987bb50e；manifest SHA-256 43493dd966b9e459e6d5fc6af9e76b603d0ce3a30f419bf6539003e61be31069；src/paph/simulation/artifacts.py；README.md

## 14　原文界定机制，运行产物支持数值

问答备用

问：实验采用了哪些公开数据？答：TLE 提供指定时段的轨道根数，用来传播卫星位置。终端速率、网关分配和天气由模型设定。四份参考文献的固定版本列在下面；原文入口、完整哈希及再分发许可见 references/manifest.json：

Xingqiu He, Zijie Ying, Chaoqun You, Yue Gao. PreHO: Predictive Handover for LEO Satellite Networks. arXiv 预印本；作者标注的 IEEE Transactions on Mobile Computing 审稿状态为大修, 2026, v1. https://arxiv.org/pdf/2603.07987v1。原文位置：User Association；Algorithm 2，原文 PDF 第 8–9 页。
Kyoungjun Park, Zhiyuan He, Cheng Luo, Yi Xu, Lili Qiu, Changhan Ge, Muhammad Muaz. Joint Optimization of Handoff and Video Rate in LEO Satellite Networks. IEEE INFOCOM 2026 会议论文；本项目引用作者的 arXiv v2, 2026, v2. https://arxiv.org/pdf/2504.04586v2。原文位置：§IV-C.3，Multi-user RL with Centralized Training and Distributed Inference，图 5，原文 PDF 第 5 页。
Po-Heng Chou, Chiapin Wang, Chung-Chi Huang, Kuan-Hao Chen, Chien-Yu Chen. Capacity-Aware Multi-UE Handover Optimization for LEO Satellite Networks Using Dueling DDQN. arXiv 预印本；作者注明已向 IEEE ICC 2027 投稿, 2026, v3. https://arxiv.org/pdf/2605.02416v3。原文位置：§IV-A，Capacity-Aware MDP Formulation，原文 PDF 第 3 页。
Mandar R. Nalavade, Gaurav S. Kasbekar, Koushik Kar. Handover Cost Optimization in LEO Satellite Networks using an RL-based Multiple-Column Selection Strategy via Branch-and-Price. arXiv 预印本, 2026, v1. https://arxiv.org/pdf/2611.29129v1。原文位置：§VI，Forced-Optimal-Column Rule，式 (25) 与 Algorithm 2，原文 PDF 第 12 页。

证据：references/manifest.json；references/papers.bib；preho:v1（User Association；Algorithm 2，原文 PDF 第 8–9 页）；park:v2（§IV-C.3，Multi-user RL with Centralized Training and Distributed Inference，图 5，原文 PDF 第 5 页）；capacity:v3（§IV-A，Capacity-Aware MDP Formulation，原文 PDF 第 3 页）；mcs:v1（§VI，Forced-Optimal-Column Rule，式 (25) 与 Algorithm 2，原文 PDF 第 12 页）
