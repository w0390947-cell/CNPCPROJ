# 控制策略与命令生命周期

本模块负责控制策略、命令分配、响应跟踪、闭锁与恢复规则。`api` 提供用例，`contracts` 提供策略、输入与结果契约；内部 `application_*` 和 `contracts_*` 不属于跨模块公开入口。

共享设备物理计算及其类型由 `resources` 拥有；本模块的旧物理入口仅作兼容导出。控制候选不能自行提交现场状态，通信接受、设备确认、模型预测和量测必须分别表达。政策约束与能力边界都不能由 UI 或适配器绕过。

维护角色及依赖以[模块登记](../../../../docs/architecture/modules.toml)为准。兼容契约变更遵守项目规范，不因文件移动改变默认策略或原任务期限。

验证入口为 `tests/unit/control/` 和 `tests/workflows/` 中控制、恢复及现场周期测试。物理边界与条件见[闭环模型说明](../../../../docs/modeling/Shared_Device_Model.md)、[集群安全说明](../../../../docs/modeling/Cluster_Recursive_Safety.md)。
