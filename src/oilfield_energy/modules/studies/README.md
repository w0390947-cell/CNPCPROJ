# 研究场景与合成输入

公开 `api` 提供确定性的场景输入生成和负荷事件校验；公开 `contracts` 定义研究配方、事件及专利二示例证据。内部 `contracts_patent2` 由契约门面导出，消费方不深导入。

研究输入保留来源、随机配置、预测与实际角色。合成场景不因引用真实场站名称成为现场实测；反事实处理必须显式记录。本模块不发现场命令，不把仿真通过写成现场验收。

`generate_external_cycle` 按配方直接生成相关秒级外部轨迹，捕获输入则保留基准再叠加原生扰动。`SecondInputPolicy` 与 `ExternalCycle` 是公开契约，来源、种子及轴完整保存在实际执行证据中。参数、变化率界与接入方式见[原生秒级输入](../../../../docs/modeling/Native_Second_Inputs.md)。

`simulate_execution_path` 通过 resources、power_flow 的公开入口编排共用的秒级离线仿真，返回状态及同一时刻的网络区间指标。它不定义设备公式或接管控制采用，见[秒级仿真说明](../../../../docs/modeling/Second_Execution_Simulation.md)与 [ADR-0073](../../../../docs/architecture/decisions/0073-linear-subcycle-simulation.md)。

维护角色和依赖以[模块登记](../../../../docs/architecture/modules.toml)为准。当前合成输入对控制契约的存量依赖仍需分阶段迁移，不能视为目标架构已完成。公开格式演进按项目规范执行。

验证入口为 `tests/unit/studies/`、`tests/integration/studies/`；输入来源和限制见[延安参考网络](../../../../docs/modeling/yanan-reference-network.md)及 `tests/fixtures/studies/README.md`。
