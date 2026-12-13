# 优化调度规则

`highs.solve_linear_dispatch` 读取以设备命令为输入的仿射交流灵敏度和设备边界，通过现有 HiGHS 适配器给出逐分钟候选。单微网工作流负责连续交流、设备路径和期末能量校核。见[有限购电备用](../../../../docs/modeling/Single_PQ_Planning.md#参考计划未获证时的有限购电备用)。

`highs.solve_feeder_active_plan` 根据单微网工作流提供的发布预测和馈线范围，生成逐设备分钟有功端点与逐线无损购电估计。储能库存按端点近似积分，调度结果进入工作流前须完成设备能力与期末库存复算。实际购电及分线运行限制由独立交流校核与原生计量判定。历史量测作为显式输入仅用于实验对照。

多设备分时段调度按设备读取可选的 `terminal_mwh`（MWh）。省略或留空时，末态由调度和物理约束共同决定。填写数值（含零）时，参考计划约束该设备的期末电量，短滚动窗口沿用其参考电量，执行结果按算例容差核对。单微网与集群各区域采用相同规则。

本模块负责规划契约、约束行、经济核算、可达性、备用及求解质量判定。公开入口为 `api` 和 `contracts`；求解器 SDK 对象不得进入这些契约。`scip` 是登记的求解适配入口，供存量 Branch Flow 求解器复用分钟 P/Q 和逐套电量约束。

研究入口 `scip.solve_distributed_cluster_intervals` 组织各区独立的 SCIP 子问题，由 HiGHS 报价主问题分配共同约束。区间进口、功率因数和电压预算的计算含义与集中模型一致。各区负责生成完整设备轨迹，集群工作流单独校核潮流和执行采用。装配调用方通过类型化求解接口注入区域分解或集中求解。见[区域报价协调决策](../../../../docs/architecture/decisions/0100-regional-dispatch-offers.md)和[模型说明](../../../../docs/modeling/yanan-cluster-objectives.md#区域报价分解)。

`IntervalBranch.minimum_receiving_mw` 可为明确指定的线路设置子端有功规划下限，单位为 MW，正值表示沿父节点至子节点受电。`None` 沿用原模型，`0` 启用标称无反送限制。集中和分布式模型都在扣除本支路损耗后的接收端施加该下限。线路的实际方向仍以独立交流校核和按计量方向积分的证据判定。

设备响应与轨迹积分通过 `resources` 的公开边界复用，规划不得拥有另一套控制物理模型。计划、可行候选、松弛参考、安全证据和现场实绩分别标识。优化成功不代表通过独立网络及执行校核。

旧 MILP 与 SCIP 入口共享 `contracts.OptimizationResult`，记录求解状态、目标值和区域结果。旧 `oilfield_energy.model.OptimizationResult` 导入仍返回同一类型。潮流、报告和执行调用方可直接导入结果契约。

`contracts.ResourceSchedule` 按设备和母线提供带时间轴的 P/Q 计划，构造时复制并冻结数值数组。旧 `resource_control_contracts` 保留同一契约导出。执行层依据实际采样和回执确认执行实绩。

`api.assess_dispatch_result` 校核已产生的规划轨迹与显式传入的区域及集群限值。仿真工作流负责读取该次算例的限值，规划校核不重新求解，也不作为现场执行验收。

仿真结果格式 4.0.0 记录选定方案的计划成本。单微网按网络、设备和执行校核判定是否通过，集群可比较分布式与集中式规划的成本偏差。结果接口在读取 2.0.0 或 3.0.0 归档时生成当前视图，省略旧无储能方案的成本、曲线及求解证据，并保留原始归档。读取 2.0.0 归档时也沿用旧成本验收项的迁移规则。小时调度结果通过同样的读取方式将 v1 归档投影为 v2，展示调度结果及其潮流校核。

维护角色及允许依赖以[模块登记](../../../../docs/architecture/modules.toml)为准。对外模式和行为兼容按项目规范执行。

验证入口为 `tests/unit/dispatch/`、`tests/integration/dispatch/`；数学依据见[联合 P/Q 规划](../../../../docs/modeling/Single_PQ_Planning.md)、[储能可达性](../../../../docs/modeling/Storage_Reachability.md)和[计算质量](../../../../docs/modeling/Computation_Quality.md)。
