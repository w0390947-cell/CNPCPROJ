# 六区取电优化的开源选型记录

2026-12-13。本轮在 GitHub 上按多微网 EMS、储能调度、分布式 OPF、鲁棒 MPC、虚拟电厂、交易及多智能体控制检索。取舍以是否改变同一接线下的可用电量、能否表达硬约束、能否用原输入复核为依据。所有第三方仓库位于项目外部依赖目录 `tmp/github-study` 下各自独立的 Git 仓库。未将开源代码复制到生产调度器。版本以本地检出为准。

| 仓库与许可 | 复核位置、输入输出与方法 | 工具、试验与选择 |
|---|---|---|
| [oemof/solph](https://github.com/oemof/oemof-solph/tree/cb22cd570f5d717f02c76d228b8bd07d70691f13) MIT | `src/oemof/solph/components/_generic_storage.py` 和 `constraints/integral_limit.py`。逐母线电源、负荷和逐台储能，平衡初末库存，输出时段流量 | 运行发布包 0.6.7、Pyomo、HiGHS。加入互斥二进制变量。三组复算见 [solph.json](solph.json)。用于独立能量核算，缺少交流与执行过程 |
| [PyPSA](https://github.com/PyPSA/PyPSA/tree/8be7ba2d6db3bdd3275e204eba590aeb6c116e09) MIT | `optimization/constraints.py` 储能状态约束，`abstract.py` 的滚动时域。接收带快照的网络，输出电源和库存时序 | Linopy 接 LP/MILP 求解器。可借鉴跨窗口库存衔接，未跑全库，不能消除固定拓扑限制 |
| [PyFlexAD](https://github.com/erc-fhv/PyFlexAD/tree/75e287b5ddb52a22f6250e4d620b5254687f5d4d) MIT | `src/pyflexad/virtual/aggregator.py` 对灵活性顶点求和，按相同权重分回设备 | 支持 Pyomo、HiGHS 等，固定依赖 numpy 1.26 系列及 pycddlib。未运行。区域合并前须保留馈线可达域，不能当作共享电池 |
| [CommonPower](https://github.com/TUMcps/commonpower/tree/fb1cf247fe23280b324091228de27886e88f0f6f) MIT | `commonpower/models/components.py` ESS 以场景参数、充放电方向和 SOC 递推，支持鲁棒控制 | Pyomo，声明 gurobipy 依赖。未调用商业求解器。吸收预测包络和方向限制，按设备极值校核 |
| [CityLearn](https://github.com/citylearn-project/CityLearn/tree/8b438c36faf55784d0d90c70d07d741e5d7238fe) MIT | `citylearn/reward_function.py` MARL 按各建筑用电平方和区域净负荷反馈，`energy_model.py` 表达设备状态 | Python，训练扩展依赖 torch。未训练。奖励和实际正向购电积分不同，策略仍需独立安全控制，物理上限不足时不投资训练 |
| [MicroGridsPy-Pyomo](https://github.com/MicroGridsPy/MicroGridsPy-Pyomo/tree/12ab0d9e309316e580eaa153789b4d715aecf897) EUPL 1.2 | `Code/Model/Constraints.py` 能量平衡和跨年 SOC 约束，支持情景与电网可用性，输出容量与时段功率 | Pyomo LP/MILP。未运行。扩容可用于工程敏感性，现有装机不变时不把扩容收益计入调度 |
| [TSG-P2P-Pricing](https://github.com/Energy-MAC/TSG-P2P-Pricing/tree/bcd7e84f910624a406b2da04314d3269a2eff26a) MIT | `code/opt_centralized.m` 用时段产能、储能及边际效用求交易量和价格 | MATLAB fmincon。未运行。交易结算无法输送功率，目前不引入站间交易收入 |
| [DOPER](https://github.com/LBNL-ETA/DOPER/tree/9d21614bc73eb53bd8b2a4aa85dd68ad9e251c69) BSD 三条款式，见 license.txt | `doper/models/battery.py` 时序功率、容量和 SOC 限制，分时购电 | Pyomo。未在本轮运行。采用独立分时费用对照，检验按费用优化对购电量造成的影响 |
| [PowerModelsADA.jl](https://github.com/mkhraijah/PowerModelsADA.jl/tree/710dd6b5448cbdfd3d323f787fbcd38c253aeef3) MIT | `src/algorithms/admm_methods.jl`，按分区 OPF 模型及优化器交换边界量 | Julia、JuMP。未运行。非线性交流一致性有价值，未授权跨区交换时先检查边界是否物理连通 |
| [DistOPF](https://github.com/GRIDAPPSD/distopf/tree/83e09102143f19784519583fc1b8b687abf98156) MIT | `src/distopf/distributed` 下空间和时间分解。径向网络分区、储能和电压目标 | 复用[已有独立试验记录](../../docs/modeling/optimization-goal/GITHUB_REVIEW_20261213.md)，本轮未宣称重跑。单上游分区不能直接代替多进线区域 |

开源筛选覆盖电量松弛、混合整数、分布式、滚动控制及数据驱动候选。调度筛选采用 SciPy 内置 HiGHS、独立编写的分线规划与交流复核。求解器选择与运行依据分开保留。需改动接线、装机或引入可转移负荷的路线仅作必要条件研究，不对外部电网下发控制。
