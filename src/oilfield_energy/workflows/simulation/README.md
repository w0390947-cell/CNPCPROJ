# 仿真执行契约

`contracts` 定义可执行仿真请求、归档请求快照、求解设置与进度事件。`SimulationRequest` 选择内置区域，`ResearchSimulationRequest` 也可供提交端与冻结的研究输入共同校验。`SimulationRequestRecord` 读取历史组合并保留原请求语义。请求校验检查场景、设备配置范围、事件范围和求解选项的兼容关系。

`contracts_result` 定义进程和 Web 共用的结果结构，复用原有历史投影与计量证据。`api.local_execution_bill` 汇集已执行的分钟费用。历史读取校核时保留计划费用、实绩、缺失证据和失败状态。

`contracts_numerical` 定义装配、场景构造及存量数值入口共用的准备输入。它包括台账、设备能力、窗口和调度边界，保留旧 `oilfield_energy.data` 类型的兼容导出。输入职责与后续适配规则见 [ADR 0092](../../../../docs/architecture/decisions/0092-prepared-simulation-inputs.md)。

`contracts_job` 定义作业状态、阶段观测和运行历史响应。`api.progress_status` 按提交的时间戳将计算进度映射为保存阶段。终态由作业协调者的结果发布流程裁决。

此边界依赖登记的调度、研究、报告及单微网和集群契约，导入时不构造具体求解器、读取资料或启动作业。仿真服务仍负责运行，`service.py` 保留已有公开名称的兼容导出。待执行输入与归档数据各按其契约校验。

验证入口包括 `tests/test_simulation_service.py`、`tests/integration/service/test_cluster_authority.py` 以及仿真和研究契约生成一致性检查。维护角色和实际消费边见[模块登记](../../../../docs/architecture/modules.toml)。

`prepared_fleet` 提供被冻结的多设备单微网与集群输入，并定义受支持的仿真输入类型。这些类型保存台账标识、请求上下文、计费输入摘要及滚动范围。已有装配及服务导入继续指向同一对象。结果层通过已有事件契约评估已完成分钟的储能电量，保留未执行项目与跨区联络线缺少电气证据的状态。
