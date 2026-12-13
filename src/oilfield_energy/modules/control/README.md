# 控制策略与命令生命周期

本模块负责控制策略、命令分配、响应跟踪、闭锁与恢复规则。`api` 提供用例，`contracts` 提供策略、输入与结果契约；内部 `application_*` 和 `contracts_*` 不属于跨模块公开入口。

`api.ActuationArbiter` 按场站合并设备能力与各所有者保留的绝对有功限额。未变更意图保留原约束，释放意图只解除对应所有者的限额。旧 `actuation_arbiter` 和 `control_contracts` 提供兼容导出。

`api.allocate_bounded_reactive_power` 将同周期无功目标分配到具体设备，应用能力区间并记录未满足的余量。山城控制的 `api_shancheng` 与 `contracts_shancheng` 提供设备策略、命令接收及保护协调。装配层提供模拟指令身份，设备写入所需的确认继续取自显式输入。

共享设备物理计算及其类型由 `resources` 拥有；本模块的旧物理入口仅作兼容导出。控制候选不能自行提交现场状态，通信接受、设备确认、模型预测和量测必须分别表达。政策约束与能力边界都不能由 UI 或适配器绕过。

`api.held_energy_return_commands` 使用既有设备响应和有符号能量积分，从当前储能 P/E 和期末目标构造带爬坡的持续功率候选。工作流负责整条路径的限值和适用期限认证。

`api.track_storage_active_endpoints` 从已知初态跟踪规划的 PCS 有功端点，在指定尾段调用同一库存恢复策略。设备模型逐步复算命令及能量。返回结果包含首次失败位置、最大端点误差和实际积分的末态库存，工作流继续核对网络限制和适用任务期限。

维护角色及依赖以[模块登记](../../../../docs/architecture/modules.toml)为准。兼容契约变更遵守项目规范，不因文件移动改变默认策略或原任务期限。

验证入口为 `tests/unit/control/` 和 `tests/workflows/` 中控制、恢复及现场周期测试。物理边界与条件见[闭环模型说明](../../../../docs/modeling/Shared_Device_Model.md)、[集群安全说明](../../../../docs/modeling/Cluster_Recursive_Safety.md)。
