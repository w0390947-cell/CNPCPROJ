# ADR 0009：原始潮流方程验收与独立快照有效性

状态：accepted（2026-09-18，用户授权修复 A08-01、A08-02）。
责任：潮流计算维护负责人；替代评审：仿真研究维护负责人。

## 决策

`modules/power_flow/application_numerics.py` 提供无 I/O 的电流计算、逐母线
原方程残差与快照校验，经 `api.py` 公开，稳定输入/结果在 `contracts.py`。
只使用 NumPy 基础数组能力，无第三方求解器、旧网络模型或研究模块依赖。
既有 AC 与场景文件在登记的公开边界消费这些规则；本次不整体迁移旧网络算法。

恒功率电流不得替换奇异电压分母。接受候选解需要电压步差和原始 PQ 残差同时
满足各自容差。残差由候选电压和串联参数按欧姆定律独立计算，不使用前推回代
已累计的负荷电流作为证明；每个非平衡母线的 P/Q 分量分别检查，防止相互抵消。
数值保护阈值与工程电压限值无关。模型和单位见 `docs/modeling/Flow_Convergence.md`。

运行点质量、完整性与有限数值在场景拓扑判断前独立记录。孤岛/不支持的拓扑
仍保留，但坏快照使阶段为 invalid_input，并阻止用转供掩盖错误。停运故障仍
可保持 not_applicable；批次的独立点位校验包含其输入，覆盖完成还要求输入有效。

## 兼容

旧函数签名的新增数值参数均为有默认值的 keyword-only 参数；场景 limits 的
新增字段放在末尾。旧结果构造增加的字段有默认值。旧 raw AC 字典的数组仍保留
最后迭代诊断，`physical_values_valid=false` 时禁止当作有效物理量，场景/分钟
对外结果继续将失败物理量置 null 或空列表。没有将既有底层数组改为 None。

新场景归档标为 `network-scenarios-v2`，增加独立 `point_inputs`、`inputs_valid`、
`topology_status` 和 PQ 残差诊断；旧字段保留。历史批次缺少独立输入证据时
inputs_valid=null、覆盖完成=false，不补造输入已验证。拓扑状态的 secure 仅指
就绪可求解，不表示潮流已通过。CSV 同时保留拓扑阻断行和坏输入行。

文件元数据由 `studies.contracts.NetworkScenarioSummaryMetadata` 校验，与旧计算
对象分离；`tools/export_network_scenario_contract.py` 从两者的权威类型生成
`contracts/studies/network_scenarios_v2.schema.json`。兼容桥接只在旧归档入口，
不增加 power_flow 与 studies 的反向依赖。严格拒绝未知字段的旧消费者需要升级
到 v2 模式；不能仅因保留旧字段就称文件完全兼容。旧对象构造仍可继续使用。

本轮不实现 A08-03 的输入内容绑定；那是另行确认的防御性增强，默认调用路径
没有观察到误配。无需新服务、协议或跨模块依赖许可。

## 验证

无解解析样例及近零扰动、宽松电压步差不能绕过 PQ 残差、逐母线误差不抵消、
固定变比/补偿及独立导纳方程对照、坏输入与各拓扑组合、转供阻断、正常点不受
坏点影响、严格 JSON/CSV、历史缺证据兼容、受影响模型/控制回归和实际 wheel。
