# 延安单微网与多微电网的 GitHub 选型复核

2026-12-13。范围为检索、独立源码复核和小算例。未改动生产调度、项目依赖、基准及验收状态。原始条款来自项目 docs 下《3.1 技术要求及方案（区域型油田电网新能源协同控制运行技术研究）630.docx》一（2）至（5）。见[验收矩阵](ACCEPTANCE_MATRIX.md)和[现有协调器的决策记录](../../architecture/decisions/0100-regional-dispatch-offers.md)。

## 选型判断

优先用 Power Grid Model 做逐端离散复核，用 DistOPF 做集中与分区候选的对照。只有在实测定价占时值得优化时，才改用持久的 HiGHS 实例。当前证据不支持整体替换现有执行器。三区域以上、至少两个子目标、考核点不倒送、上级连接点平均考核功率因数达到 0.9 以上和节点电压合规，均需在同一执行序列上重新核算。单网需要保留现行版同输入、同首末库存及既有购电量口径，费用另列。

| 源码及固定版本 | 许可证文件 | 直接价值及限制 |
|---|---|---|
| [GRIDAPPSD/distopf](https://github.com/GRIDAPPSD/distopf/tree/83e09102143f19784519583fc1b8b687abf98156) 1.2.0 | LICENSE.md，MIT | Python 三区域 ADMM 接口、四区域 ENAPP、储能和多目标候选。每区要求一个上游母线，不能将多进线行政区域直接视为一个子树。 |
| [PowerGridModel/power-grid-model](https://github.com/PowerGridModel/power-grid-model/tree/2f913cd3ba1f48693999c4928a785dcad38451bf) | LICENSE，MPL-2.0 | Python/C++ 批量潮流及失败场景定位。可原样保留现有连续区间证明，另核验原生采样点，不能从离散点推出采样间无越限。 |
| [LBNL-ETA/DOPER](https://github.com/LBNL-ETA/DOPER/tree/9d21614bc73eb53bd8b2a4aa85dd68ad9e251c69) 2.7.0 | license.txt，保留 LBNL 原文 | 分时费用、充放电互斥、按时段限制外送、按 SOC 分段限制功率。适合独立经济基线。源码审阅，未运行。 |
| [cvxgrp/cvxopf](https://github.com/cvxgrp/cvxopf/tree/597057cf939d7d01817485b625985f92f171f1e6) 0.1.0 Alpha | LICENSE，BSD-2-Clause | 多时段有损储能、期末约束、松弛审计和滚动末窗测试。导入依赖 cyipopt。源码审阅，未运行。 |
| [mkhraijah/PowerModelsADA.jl](https://github.com/mkhraijah/PowerModelsADA.jl/tree/710dd6b5448cbdfd3d323f787fbcd38c253aeef3) 0.1.5 | LICENSE.md，MIT | 自适应 ADMM、共享变量与协调残差对照。需要 Julia 和 JuMP，复用现有 Python 区域模型的成本更低。源码审阅，未运行。 |

五个浅克隆均保留在工作区 tmp/github-study 中，未改上游文件。另评估了 [PNNL OEDI-SI](https://github.com/pnnl/oedisi_dopf)、[OpenDSS 逆变器控制](https://github.com/dss-extensions/dss_capi/blob/master/src/Controls/InvControl.pas)、[OPEN](https://github.com/EPGOxford/OPEN)、[LightSim2Grid](https://github.com/Grid2op/lightsim2grid) 等。前两项适合后续通信和逆变器控制场景，后两项暂未发现比当前入选方案更直接的接入优势。未作性能排名。

## 试验和排除条件

1. **DistOPF 上游测试**。首次缺 Ipopt 且默认 pytest 临时目录拒绝访问，12 通过、6 失败、3 错误、3 未选。装入已校验的 [Ipopt 3.14.20](https://github.com/coin-or/Ipopt/releases/tag/releases/3.14.20)，临时目录改在隔离目录内，再执行储能动态、分布式接口、IEEE 123 四区最小网损对照，含慢测共 24 通过，6 条警告。三区域 ADMM 接口测试只做一轮及重放，不能证明收敛。
2. **独立四区复算**。沿用[上游四区域拓扑](https://github.com/GRIDAPPSD/distopf/blob/83e09102143f19784519583fc1b8b687abf98156/tests/test_enapp_integration.py#L200-L238)，在两份独立的 IEEE 123 案例上比较 LinDistFlow 最小网损。集中单次 0.584 秒，串行 ENAPP 22.899 秒，16 轮收敛，容差 1e-6。对齐 130 行母线及 129 行支路，两边键唯一且匹配。三相最大绝对差分别为电压 3.25e-7、有功 1.12e-16 以内、无功 7.79e-7 以内，按模型标幺值。未比较不可直接相加的区域目标值。该算例 gen_data.csv 只有表头，不能据此判断高风光工况表现、全局最优或并行速度。
3. **高发电双馈线反例**。自建三节点平衡三相，无损线性支路有功，支路 1 负荷 0.3、可发 1.2，支路 2 负荷 1.5，均为三相合计标幺值。最小化有符号上游功率。仅对总受电设置 0.003 下界时，两线为 −0.9、1.5，总计 +0.6。改为逐线下界，两线为 +0.003、1.5。0.003 仅为合成测试值。甲方原文限定考核点。工程中必须从台账读取考核端及符号，不能自行扩展或缩减范围。
4. **目标函数审查**。[DistOPF 目标函数](https://github.com/GRIDAPPSD/distopf/blob/83e09102143f19784519583fc1b8b687abf98156/src/distopf/pyomo_models/common/objectives.py)中的上游有功是带符号和，默认电压偏差为 (V²−1)² 之和，线性潮流损耗目标采用 R(P²+Q²) 近似。项目应用显式逐线正向购电、原母线时间加权平均 |V²−1| 和独立交流网损。储能模型在部分工况下允许同时充放电并警告，必须保留原互斥、效率、爬坡与期末事件复算。需保留 SVG、风光可用量、联络线 P/Q 及功率因数的原约束。
5. **Power Grid Model**。使用已发布 1.13.259 二进制包运行克隆仓库中的 test_multi_dimensional_batch.py，12 项通过。未从源码编译。另测 10 kV 双节点，R=0.2 Ω、X=0.3 Ω，负荷端分别为 +1、0、−1 MW，非零工况 Q=0.2 Mvar。首端为 +1.002091、0、−0.997926 MW。按[上游端点约定](https://github.com/PowerGridModel/power-grid-model/blob/2f913cd3ba1f48693999c4928a785dcad38451bf/docs/user_manual/components.md#L106-L110)，两端均以流入线路为正，受端取 −p_to，损耗取 p_from + p_to。与负荷值及 3RI² 比较绝对误差均小于 0.01 W。
6. **[HiGHS](https://github.com/ERGO-Code/HiGHS)**。项目现有 highspy 1.15.1、SciPy 1.18.1。模拟 6 区、24 项耦合约束、12 轮每轮新增 6 份报价，预生成矩阵，固定种子 126。预热 2 组后取 10 组中位数。每 12 次可行 LP 定价，SciPy linprog 重建 37.22 ms，原生 highspy 单线程重建 15.85 ms，原生单线程追加列 4.42 ms。各轮可行性、目标和耦合对偶差均在 1e-7 内。仅同一原生接口重建与增量之比约 3.58。未覆盖首阶段不可行松弛、整数报价选取、区域 SCIP、退化多解和交流验证。每批节约数十毫秒，不能据此宣称集群整体提速。
7. **DOPER 集成风险**。[储能模块](https://github.com/LBNL-ETA/DOPER/blob/9d21614bc73eb53bd8b2a4aa85dd68ad9e251c69/doper/models/battery.py#L284-L289)按真值判断期末 SOC，零目标有被漏掉的风险。wrapper 导入时调用 [utility.py](https://github.com/LBNL-ETA/DOPER/blob/9d21614bc73eb53bd8b2a4aa85dd68ad9e251c69/doper/utility.py#L60-L80) 中可能写入 Pyomo 安装文件的操作，还会检查求解器并尝试安装。只建议隔离对照，勿在主环境导入。

## 延安工程优先顺序

1. 先冻结实际考核点映射。在杏塞线、沙集三线及新寨容量紧张支路选正向、近零、突变前后和反向样本，对照 P/Q、端点符号、变比、并联补偿、节点电压和损耗。若仍要求禁止杏塞线杏河站侧送出，在现有接线下应保留不可行结论，见[站侧双向计量证据](EXPERIMENT_LOG.md#六区原生站侧双向计量约束)。
2. 单网将 DistOPF 作为候选生成器，先比较山城、沙集和其他站点的午间高出力及傍晚陡降。在相同原始输入、时限和逐台库存下，比较正向购电、费用和弃电，拒绝任何未通过原连续交流校核的候选。
3. 集群对真实耦合边界构造至少三区域。对比原集中式、现有区域报价、DistOPF 集中和分区方案，记录电压偏差、网损、平均功率因数、最大越限、区域边界残差、超时率、安全备用占比和总耗时。无真实跨区支路时保留共享上级预算，不虚构联络线。先测各环节耗时占比，再决定是否替换定价接口。

## 复现索引

工作区 tmp/github-study 下有 env-freeze.txt、distopf-check.txt、distopf-rerun.txt、pgm-check.txt，独立小试脚本与同名 txt 为 enapp-probe、feeder-probe、pgm-probe、pricing-three。脚本仅使用上游公开样例或合成数据。目录受 Git 忽略，清理临时目录会移除本机证据。Python 3.12.1，Ipopt Windows 发行包 SHA-256 为 1fd1de97d3e8e48c298f6ccf5ac91cbfc417b42c61262c08d193fd14117e9098。其余版本见环境清单。
