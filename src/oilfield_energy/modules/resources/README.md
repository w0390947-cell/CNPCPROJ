# 设备与物理模型

本模块拥有设备身份、能力边界，以及单微网和集群共用的设备响应与储能能量演化。控制策略、执行许可、任务仲裁和网络安全认证由相应控制模块及工作流负责；本模块不取数、不发设备命令。

公开入口为 `resources.api` 和 `resources.contracts`。模型实现位于私有 `domain/`；调用者不得深导入。允许依赖、维护与替代评审角色以[模块登记](../../../../docs/architecture/modules.toml)为准。

`sample_device_path` 沿原周期线性轨迹提供默认 1 s 的状态与解析能量推进；`refine_device_path` 比较 1、0.5、0.25 s。两者不改变分钟控制周期或设备模型语义，见[秒级仿真说明](../../../../docs/modeling/Second_Execution_Simulation.md)。

`execute_available_path` 提供共享的 `availability-limited-v1` 受限执行，记录能力强制下降与有界恢复；`refine_available_path` 在固定秒级外部结点和固定物理路径上检查细化积分一致性。它们不修改上层指令，也不自动获得基础模型证书，见[受限执行说明](../../../../docs/modeling/Native_Second_Inputs.md)。

现行 `cluster-device-v1` 按滞后关系计算周期末值，周期内沿初末功率线性过渡；储能按充放电效率分段积分，并检查功率过零处的内部能量极值。功率单位 MW、无功 Mvar、能量 MWh，模型步长单位 min。资源数组顺序必须与模型资源身份一致。纯计算返回预测或证明对象，不意味着设备已执行。

`control.api` 和 `control.contracts` 中既有设备模型名称保留为同一函数或类型的兼容导出，不维护第二份公式。尚未发布弃用通知，不开始计算删除窗口。历史模型的执行限制不因迁移放宽。原未登记的 `kernel.storage_energy` 路径随本次工作区迁移退出；其所有生产调用已转向本模块。

验证入口：`tests/unit/resources/`、`tests/unit/control/test_shared_device_model.py`、`tests/integration/dispatch/test_shared_storage_energy.py` 和 `tests/workflows/test_unified_single.py`。模型与迁移依据见[ADR 0069](../../../../docs/architecture/decisions/0069-resource-model-ownership.md)、[闭环模型说明](../../../../docs/modeling/Shared_Device_Model.md)及[联合 P/Q 规划](../../../../docs/modeling/Single_PQ_Planning.md)。
