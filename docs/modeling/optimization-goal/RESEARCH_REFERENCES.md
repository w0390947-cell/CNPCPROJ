# 算法与开源调研

| 实现 | 适用研究 | 当前采用范围 |
| --- | --- | --- |
| [HiGHS](https://github.com/ERGO-Code/HiGHS) 与 [SciPy linprog](https://docs.scipy.org/doc/scipy/reference/optimize.linprog-highs.html) | 线性规划，快速估计冻结输入下的购电及费用改善空间 | 复用项目现有 SciPy 1.18.1 的 HiGHS 入口。 |
| [pandapower](https://github.com/e2nIEE/pandapower) | 独立交流稳态对照，先在小径向网比较线路、变压器分接及并联补偿 | 待按项目标幺值和端点功率方向建立对照。 |
| [PYPOWER](https://github.com/rwl/PYPOWER) | Newton 交流稳态对照，复核 PCC、母线和支路端点 | 5.1.19，许可证元数据为 BSD。单独安装在临时目录，使用 Newton 求解入口。汇总 API 在当前 NumPy 上因旧 `in1d` 导入失败，直接求解入口可用。 |
| [PowerModelsDistribution.jl](https://github.com/lanl-ansi/PowerModelsDistribution.jl) | 配电网 Branch Flow 模型与三相不平衡交流潮流对照 | 待核实三相输入资料。 |
| [PowerModelsDistribution 的模型目录](https://github.com/lanl-ansi/PowerModelsDistribution.jl/blob/main/docs/src/manual/formulations.md) 与 [GDM Flow 的 LinDistFlow](https://github.com/NLR-Distribution-Suite/gdm-flow/blob/main/docs/solvers/lindistflow.md) | 对照配电网线性候选的适用条件及其与独立交流校核的分工 | 复用项目既有径向交流计算的有限差分和 SciPy HiGHS。沙集候选仍须通过原设备及连续交流约束。 |
| [PowerModelsDistribution 的多网络 OPF](https://lanl-ansi.github.io/PowerModelsDistribution.jl/stable/reference/problems.html) 与 [PowerModels 的多时段和多场景输入](https://lanl-ansi.github.io/PowerModels.jl/stable/multi-networks/) | 对照用多份工况约束共同决策的模型组织方式 | 对已公布的负荷切换，用同一设备端点分别构建切换前后的电压预测，复用项目 HiGHS 和原连续 AC 证书。 |
| [OPEN 的多时段配网约束及滚动控制](https://github.com/EPGOxford/OPEN/blob/master/docs/overview.rst) 与 [DistOPF 的配网优化](https://github.com/GRIDAPPSD/distopf) | 对照优化时标和电压、支路核验的关系 | 集群保持原分布式区域报价求解。对固定时段候选将分钟负荷包络交给项目原径向 AC 证明，按需回退到同步分钟核验。 |
| [PowerModelsDistribution 数学模型](https://lanl-ansi.github.io/PowerModelsDistribution.jl/stable/manual/math-model.html) 与 [Farivar、Low 的支路潮流模型](https://smart.caltech.edu/papers/relaxconvex.pdf) | 对照径向网支路接收端有功与电流的关系，收紧全天购电下界 | 研究脚本从原始计费采样推导线路损耗下界，沿用现有 HiGHS 松弛求解及数值复核。 |
| [PowerModelsADA.jl](https://github.com/mkhraijah/PowerModelsADA.jl) 与[原始论文](https://arxiv.org/abs/2304.00639) | 区域子问题、协同变量、残差和分布式 OPF 对照 | 优先复用项目已有协调接口，验证区域动态计划、集群聚合目标和安全采用的接合。 |
| [SCIP RENS](https://scipopt.org/scip/doc/html/heur__rens_8c.php) 与 [PySCIPOpt 原始启发式测试](https://github.com/scipopt/PySCIPOpt/blob/master/tests/test_heur.py) | 利用连续松弛给原混合整数问题提供原始候选 | 保留项目的 Clarabel 固定储能模式候选和 SCIP 原模型检查。杏河短窗中，按求解目标构造候选的试验未在原预算内通过独立交流复核。 |
| [NREL RAVIS](https://github.com/ravis-nrel/ravis) 与 [IEEE PES PGLib-UC](https://github.com/power-grid-lib/pglib-uc/blob/master/MODEL.tex) | 区分新能源可用功率变化与设备调节速率 | 首分钟证书沿用项目原生扰动、设备响应与交流区间实现。公开方案用于对照边界定义。 |
| [do-mpc 多阶段 MPC](https://github.com/do-mpc/do-mpc/blob/master/documentation/source/theory_mpc.rst) | 对照在滚动预测中引用新观测的时序及未来输入覆盖 | 已用保持型捕获曲线的扰动折点和原生样本量化固定设备可用量与观测更新的经济空间。项目按设备响应、连续交流和有限备用续接分别校核可执行性。 |
| [pandapower 的多机有功平衡](https://github.com/e2nIEE/pandapower/blob/develop/pandapower/build_gen.py) | 多台设备分摊同一有功平衡量 | 已有项目分配器支持设备上下界及聚合功率，用于构造备用候选。独立交流校核继续按本项目的同一插值时刻及设备响应认证。 |
| [IBEX](https://github.com/ibex-team/ibex-lib) 与[区间二分说明](https://ibex-team.github.io/ibex-lib/interval.html) | 区间不足以判定时划分参数域，保留各子区间的外向包络 | 对照二分方法，使用项目既有有理数舍入、径向 AC 包络和共享设备响应时间。没有引入外部依赖。 |
| [TOPPRA](https://github.com/hungpham2511/toppra/blob/develop/README.md) 与[可控集算法论文](https://arxiv.org/abs/1707.07239)，[PyPSA 储能约束](https://docs.pypsa.org/v1.2.4/user-guide/optimization/storage/) | 从期限状态反推可控集合，核对逐储能能量约束及滚动末态交接 | 对照沙集滚动目标结束后的储能恢复。继续采用项目储能的响应、爬坡和有符号电量积分；研究候选须通过原期限和连续 AC 证明。 |
| [do-mpc 可行性说明](https://github.com/do-mpc/do-mpc/blob/master/documentation/source/FAQ.rst) | 对照滚动时域问题失去可行解时的处理和终端约束角色 | 备用沿用项目独立核验过的期限和可执行轨迹。购电比较使用项目连续交流证书的保守区间。 |
| [PyPSA 的储能有功设定](https://github.com/PyPSA/PyPSA/blob/master/docs/release-notes.md) 与 [PowerModelsAnnex 的交流支路端点](https://github.com/lanl-ansi/PowerModelsAnnex.jl/blob/master/src/model/ac-opf.jl) | 对照固定储能有功与按支路端点区分约束 | 复用项目 HiGHS 有功固定与交流灵敏度入口。实际设备、有功方向、线路无功及电压继续按项目电气模型单独复算。 |
| [PyPSA 的储能约束实现](https://docs.pypsa.org/latest/api/networks/constraints/) 与 [BESS Optimization 的储能爬坡对照](https://github.com/snoqDS/bess-optimization) | 对照逐设备库存递推、功率和爬坡的作用 | 保持项目现有库存效率与原设备响应模型，从换向目标反推可达的功率区间，并以独立设备路径检查决定是否采用。 |
| [PyPSA 的时间权重](https://github.com/PyPSA/PyPSA/blob/master/docs/release-notes.md) 与 [oemof-solph 的时段长度定义](https://github.com/oemof/oemof-solph/blob/dev/src/oemof/solph/_models.py) | 对照储能时间步、能量递推和计费时段的关系 | 使用实际时槽长度积分，五分钟时槽沿用所属的冻结电价，不改写工程输入。 |
| [PyPSA 的相邻时段爬坡约束](https://github.com/PyPSA/PyPSA/blob/master/docs/user-guide/optimization/unit-commitment.md) | 对照逐设备相邻时段功率约束及滚动调度的初态继承 | 沙集的研究模型复用项目 HiGHS 适配器，以冻结的实测开窗状态为起点，联合估计各线风光和储能的分钟有功调度。末态和连续交流仍由原模型校核。 |
| [ijson 3.6.0](https://pypi.org/project/ijson/3.6.0/) | 逐项读取大型集群证书归档 | 仅用于离线审计。安装在独立结果目录，保留 wheel 的 BSD-3-Clause 与 ISC 许可证文件；生产依赖未增加。 |
| [Princeton 加权区间调度](https://www.cs.princeton.edu/~wayne/kleinberg-tardos/pdf/06DynamicProgrammingI.pdf) 与 [weighted-intervals](https://github.com/EliahKagan/weighted-intervals) | 对照有重叠时窗的收益求和及兼容前序窗口选择 | 用有窗口数量上限的动态规划选取兼容组合，权重沿用项目 HiGHS 购电筛查。交流校核独立判定是否采纳，未引入外部包。 |
| [MATPOWER `get_losses`](https://matpower.org/docs/ref/matpower7.1/lib/get_losses.html) 与 [CVXOPF](https://github.com/cvxgrp/cvxopf/) | 对照交流解上的支路串联损耗，以及多时段规划和滚动回代的分工 | 延安分区恢复复用项目支路端点功率和设备轨迹采样，对同一开端量测及已发布的下一分钟预测计算网损差。候选安全性沿用独立联合证书。 |
| [DistOPF](https://github.com/Scalelab-wsu/distopf) 与 [pandapower OPF](https://pandapower.readthedocs.io/en/latest/opf/formulation.html) | 对照决定无功分配时保持已给有功和输入网络，比较电压、容量与损耗 | 本项目复用现有径向交流灵敏度和 HiGHS，保留原固定变比及设备模型。线性筛查产生候选，然后逐区复核原生交流安全及续接。 |
| [Oxford OPEN 多时段控制](https://github.com/EPGOxford/OPEN/blob/master/docs/overview.rst) | 对照开环参考、滚动控制和非线性潮流复算的边界 | 网损控制沿用项目设备轨迹、有限备用、径向交流核算及 HiGHS 分区选择。完整候选与分区候选按同一起点及恢复时长比较目标。 |
| [GridAPPS-D DistOPF](https://github.com/GRIDAPPSD/distopf) · [PowerModels 约束细化](https://lanl-ansi.github.io/PowerModels.jl/stable/utilities/) | 对照线性候选、实际电气约束和校核失败后的重求 | 复用原交流灵敏度、HiGHS 和连续交流证书。按实际电压限值构造的候选须通过全时段安全和严格购电改善后才可采用。 |
| [pandapower 无功下垂控制](https://pandapower.readthedocs.io/en/latest/control/controller.html) 与 [MATPOWER 径向潮流](https://github.com/MATPOWER/matpower/blob/master/lib/radial_pf.m) | 对照局部无功调节和径向潮流的后退前推时序 | SVG 试验复用既有设备爬坡路径和集群分区选择。精确注入电流试验保留原潮流迭代次序、收缩判据和向外舍入。 |
| [CPython gzip](https://github.com/python/cpython/blob/3.12/Lib/gzip.py) | 核对压缩流末尾校验及拼接成员读取 | 复用标准库读至归档结尾，分别验证压缩文件摘要、条数、逐项重算结果及完整性。损坏归档不能用作恢复来源。 |
| [SciPy 线性规划](https://github.com/scipy/scipy/blob/main/scipy/optimize/_linprog.py) · [PyPSA 版本记录](https://github.com/PyPSA/PyPSA/blob/master/docs/release-notes.md) | 调度分解、跨时段库存与恢复 | 区域报价沿用 SCIP，联合选择沿用 HiGHS。电量期限和原生设备滞后、爬坡、联合电气安全仍由项目控制器校核。 |
| [SciPy 标量求根](https://github.com/scipy/scipy/blob/main/scipy/optimize/_zeros_py.py) | 考察保留括区及插值的适用条件 | 本地已有精确有理数积分和二分。分段功率限幅、分辨率和停稳判据可能形成平台，先试有限次插值，未达内部残差则仍用原二分，且必须通过原区间证明。无新增第三方源码或库。 |
| [PyPSA-Eur 滚动求解](https://github.com/PyPSA/pypsa-eur/blob/master/scripts/solve_network.py) | 核对滚动窗口和库存边界的分工 | 保留本项目的原始库存期限和离散执行器，跨窗时复用精确匹配的功率轨迹，后续库存仍逐分钟验证。 |
| [pandapower 设备容量与调节变更记录](https://github.com/e2nIEE/pandapower/blob/develop/CHANGELOG.rst) | 参考容量饱和和 Q 能力边界 | 单网使用已有 HiGHS 线性候选、device_response 与区间证明，补查 P、Q 不同时停稳时的斜率约束，未导入新运行时。 |
| [PYPOWER runpf](https://github.com/rwl/PYPOWER/blob/master/pypower/runpf.py) · [Newton](https://github.com/rwl/PYPOWER/blob/master/pypower/newtonpf.py) | 独立牛顿潮流复算 | 复用既有隔离版 5.1.19 和原对照脚本的变比、补偿、功率符号换算，增加秒级节点残差与连续归档复核。版本声明及许可证保存在 20261210 工件目录。 |
| [PowerModelsAnnex AC OPF](https://github.com/lanl-ansi/PowerModelsAnnex.jl/blob/master/src/model/ac-opf.jl) | 对照功率平衡、支路物理限值及目标建模 | 启动候选沿用项目已有分布式区域报价和全时段过渡校核，保留已有获证备用进行同预测比较。 |

### 调节资源优先级与独立认证

参考 [Total-RD/pymgrid 发布记录](https://github.com/Total-RD/pymgrid/releases) 的规则控制与模块优先顺序。直接按固定优先表执行无法证明本项目各进线方向、储能回归期限和区域交流轨迹。只借鉴候选排序思想，沿用本地约束、目标跟踪和认证模块。仅在线性购电目标、储能空闲且全部电量已经进入任务区间、无受保护日程时，按可用出力下界与单周期爬坡共同限制的调节余量排序。保留原优先分配前三项并共用原搜索次数上限。无第三方源码或运行依赖引入。

### 线路送出与空载充电诊断

参考 [pandapower 拓扑分析](https://github.com/e2nIEE/pandapower/blob/develop/doc/topology/examples.rst) 的带电连通分量处理。冻结算例已有径向树和支路顺序，使用本地 downstream_buses 查询子树，保留未投入计量记录。隔离复用已登记的 [PYPOWER makeYbus](https://github.com/rwl/PYPOWER/blob/master/pypower/makeYbus.py) 5.1.19 生成两端 π 型导纳，结合 SciPy brentq 在额定电压反求总充电电纳，按时间留出评估。参数只作物理解释对照，不能推定外部接线。

### 集群连续秒级外包

参考 [JuliaIntervals/IntervalArithmetic.jl](https://github.com/JuliaIntervals/IntervalArithmetic.jl) 的区间外包运算思想。复用已有 certify_sampled_ac_window、receiving_active_lower_bounds 和精确有理数联合边界比较，避免引入第二套区间类型及跨运行时转换。范围过宽时采用原逐段算法。

### 规划余量

调查 [PowerModelsDistribution.jl 的网络模型](https://github.com/lanl-ansi/PowerModelsDistribution.jl/blob/main/docs/src/manual/formulations.md)，包括线性支路潮流和在给定工作点线性化的路径。此处已有径向交流点与区间计算，直接复用它们测量开端运行点的电压及无功偏移。余量只影响候选求解，最终仍以原步长、原物理限制与交流证明判定。

### 联络线交换量与时基（2026-12-12）

复核 [GB/T 34930-2017 登记信息](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=A30E47E7305A5C9FCEA150257F475567)，条款核查见验收矩阵 6.1。参考 [PyPSA 相邻时点爬坡限制](https://github.com/PyPSA/PyPSA/blob/master/docs/user-guide/optimization/unit-commitment.md) 分开核对上升和下降。按本工程站端受电正向、连续逐秒样本计算滑动差分，限制由实际调度协议提供。没有复制第三方代码或增加依赖。

### 固定有功无功调节（2026-12-12）

[GRIDAPPSD DistOPF](https://github.com/GRIDAPPSD/distopf/blob/main/README.md) 的配电网优化允许将无功作为控制量，用于降损与调压。实验以已有径向交流求解器计算实际分支两端功率和电压，复用本地已有 [SciPy SLSQP](https://github.com/scipy/scipy/blob/main/scipy/optimize/_slsqp_py.py) 1.18.1 求有界候选，显式检查每一项残差。只在实验层增加调用，不引入外部源码或新依赖。

### 联络线假设转供与独立交流复算

参考 [pandapower 的开关连通图](https://github.com/e2nIEE/pandapower/blob/develop/pandapower/topology/create_graph.py)，按电气连通分量而非原行政分区区分电源。原生径向模型只允许单一平衡节点，跨区研究算例显式核对移交区域、死端负荷及并联电纳。独立复用已登记的 [PYPOWER](https://github.com/rwl/PYPOWER) 5.1.19 牛顿潮流校核电压、潮流方向和各分支两端有功无功。一次接线与容量依据见[跨区供电边界](../../甲方资料核对/06-当前算例逐项映射.md#两版集群的跨区供电边界)及[线路容量](../../甲方资料核对/07-线路容量对照.md)。

### 二进制测量值的精确累加

检索并阅读 [CPython 3.13 statistics._sum](https://github.com/python/cpython/blob/3.13/Lib/statistics.py#L156-L211)。借鉴按整数比累加、最终再构造分数的思路。项目输入是有限二进制浮点，分母为 2 的幂，故采用整数移位对齐，保留原有 Fraction 和向外舍入端点。未依赖标准库私有函数。覆盖极小非正规数、极值相消、随机指数和非有限输入。

### 分区功率指令及微电网群运行要求

从 GitHub 检索 [OpenEMS 的 ManagedSymmetricEss](https://github.com/OpenEMS/openems/blob/9bcdc606506ba39fc3626d8909ebb46b5216cb8e/io.openems.edge.ess.api/src/io/openems/edge/ess/api/ManagedSymmetricEss.java)，关注设备有功调节边界的接口分工。本项目沿用已有设备响应模型和 HiGHS 整数规划封装实现区域可调量分配，未移植外部控制器。cluster_exchange_request 的输入仅用于离线增量调度试验。

[GB/T 43463 中文节选](https://xycost.com/archives/326671)可定位至群级运行信息、计划形成、调度曲线与实时响应。[GB/Z 44789 译文预览](https://chinastandards.org/standards/gb-z-44789-2024)仅用于定位频率动态和并离网问题，5.1 只读到部分文字。正式适用性以合同引用的中文标准和现场协议为准。见验收矩阵更新。气象原始数据及 PV、风电换算依赖另见[第三方来源](THIRD_PARTY_SOURCES.md)。


### 分区调度增量组合

对照 GitHub 上的离散背包与 [SciPy cKDTree.query](https://github.com/scipy/scipy/blob/main/scipy/spatial/_ckdtree.pyx)，后者在 p=1、eps=0 时可按绝对差求最近邻。每区必须选一个完整动作，正负两轴同时跟踪且可能存在不可接受的组合，传统单容量背包不能直接表达。将两组区域的枚举结果分别记为 (P₁,Q₁,C₁)、(P₂,Q₂,C₂)，以 (ΔP−P₁,ΔQ−Q₁,−C₁) 检索后半组，距离正好等于两轴残差绝对值之和加非负调节代价 C₁+C₂。排除 b 个组合时每行取至多 b+1 个邻居。规模过大时回退 HiGHS。分区先验过滤与联合物理校核均在检索外完成，枚举最优性限于离散报价。

### 因果负荷预测和精确区间计算

- [OpenEMS 公开调节示例](https://github.com/OpenEMS/openems/blob/develop/doc/modules/ROOT/pages/gettingstarted.adoc)以并网点、储能与负荷量测做功率平衡。[statsmodels 的递归最小二乘示例](https://github.com/statsmodels/statsmodels/blob/main/examples/python/recursive_ls.py)用扩展窗口估计。为适应分钟负荷变化，试验按区、按轴使用项目已有 NumPy 的 linalg.lstsq，最近 60 或 180 个可用差分样本拟合带截距的两阶模型。只用截至当前的量测，首 15 个差分前保持现值，预测限制在历史增量与零组成的范围。未移植储能控制代码，未引入 statsmodels。
- [CPython functools](https://github.com/python/cpython/blob/main/Doc/library/functools.rst) 提供容量受限的 lru_cache。扰动采用种子、通道键和结点序号作为纯函数输入。设备能力缓存完整包含额定容量、P/Q 边界、Q/P 比及当前 Q。[Fraction 的实现](https://github.com/python/cpython/blob/main/Lib/fractions.py)保留为基准。对同段每秒求值只需对起点、斜率和容量取一次公分母，整数计算裁剪，转浮点后用交叉乘积决定是否向外移动一个相邻值。

### 共享上级等值电源

查阅 [PYPOWER](https://github.com/rwl/PYPOWER)、[PowerDiff.jl](https://github.com/grid-opt-alg-lab/PowerDiff.jl) 和 [cvxopf](https://github.com/cvxgrp/cvxopf)。前者可独立求解含变比和并联导纳的交流方程，已复用既有 PYPOWER 5.1.19。后两项的灵敏度和跨时段建模思路可参考，既有径向模型具备相同字段和独立验证入口，未引入额外运行时。使用 SciPy HiGHS 在径向潮流工作点更新 SVG 电压灵敏度，验收时回到原响应和非线性交流模型。

### 分布式电源异常响应证据边界（2026-12-12）

- [GB/T 33592-2017 登记](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FA3598C1087C71E90DF5E0E71F25EECF)、[适用范围说明](https://www.ccpitep.org.cn/cnt_9786.html)、[英文预览第 7、8 章](https://chinastandards.org/standards/gb-t-33592-2017)。按甲方版本暂将 7.6 的用户内部 10（6）至 35 kV 且向公用网送电、7.7 的公用网并网分列。前者涉及无功范围、并网点电压和公共连接点功率因数及协议，后者还要查接受无功电压调度指令的功能。现有 P/Q 请求与能力、交流校核仅为模型证据，缺逐设备接入类别及调度协议。
- 按上述译文 8.1、8.2，直连公用 10（6）kV 或经 35 kV 接网的分布式电源，低穿另查 GB/T 33593-2017。针对持续过压定义临时筛查，超过 110% 且不足 135% 的脱网时限取 2 s，达到 135% 取 0.2 s。用户侧 10（6）kV 和 220/380 V 的 8.3 另有表格，未取得完整表文，不套用。需核对中文原文、测量定义、接线、协议、事件录波和设备试验，脚本不得用于整定或现场控制。
- 检查 [python-comtrade](https://github.com/dparrini/python-comtrade) 的录波读取与 [Sandia SVP](https://github.com/sandialabs/svp_1547.1) 的测试组织方式。工程资料未发现可配对的故障录波及并网开关时标，未引入解析依赖，未用 IEEE 1547.1 判据替代甲方标准。

### 多方向交流灵敏度（2026-12-12）

核对 [PYPOWER 节点功率导数](https://github.com/rwl/PYPOWER/blob/master/pypower/dSbus_dV.py) 和 [导纳矩阵](https://github.com/rwl/PYPOWER/blob/master/pypower/makeYbus.py)。由于容量采用双端较大值、绝对值等非光滑约束，保留同方向有限差分。在 common_batch_sensitivity 中实际复用本地 PYPOWER 5.1.19 的 makeYbus 和 SciPy 稀疏 LU，所有候选共享节点与两端支路导纳。仅给开窗估算提速，仍以原径向求解器和独立区间校核确认执行结果。

### 分区负荷增量的已发布预测修正（2026-12-12）

- 核对 [River SNARIMAX](https://github.com/online-ml/river/blob/main/river/time_series/snarimax.py) 的外生输入与时序递推组织以及 [scikit-learn Ridge](https://github.com/scikit-learn/scikit-learn/blob/main/sklearn/linear_model/_ridge.py) 的正则回归。工程环境有 SciPy，直接调用 [scipy.linalg.solve](https://github.com/scipy/scipy/blob/main/scipy/linalg/_basic.py) 求解各区域小型正定线性系统，无新增依赖。仅预测外部净负荷变化，不将学习结果用作安全证据。

- 末段修正复用 [SciPy 的 Savitzky–Golay 系数实现](https://github.com/scipy/scipy/blob/main/scipy/signal/_savitzky_golay.py)，在已完成观测的最右端分别估计一次多项式的值和导数，外推余下 7 秒。比较 [SciPy 稳健斜率估计](https://github.com/scipy/scipy/blob/main/scipy/stats/_stats_mstats_common.py) 和 [ruptures](https://github.com/deepcharles/ruptures) 的变点识别思路，暂不引入新依赖。避免用中心化滤波或事后峰值定位读取未来量测。
