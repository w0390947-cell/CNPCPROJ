# 固定状态设备能力校核

模型标识：`device-capability-v2`。负责人：潮流计算维护负责人；能力语义由设备建模维护负责人维护，候选采用由设备控制维护负责人维护。对应审计问题 A2。

## 输入、方程与输出

输入是具有稳定资源 ID、母线 ID、类别及明确 P/Q 的不可变 `DeviceState`。P（MW）、Q（Mvar）以注入网络为正；储能充电 P 为负。静态权限为 P、Q 上下界和 S（MVA）上界；风机另携带 `resources.contracts.WindReactiveCapability`，保持完整曲线，不能只携带原 P 下计算的 Q 界。

对每一台风机，在待校核工作点的 P 下要求：

```text
P >= 0
Pmin <= P <= Pmax
Qmin <= Q <= Qmax
hypot(P, Q) <= min(Sstatic, Scurve)
abs(Q) <= min(Qabsolute, k*P, sqrt(max(0, Scurve^2 - P^2)))
```

未声明 k 或绝对 Q 额定值时，资源契约按其显式兼容语义省略对应项；容量圆仍有效。必须单独检查 S，防止 P>S、Q=0 因平方根取零而通过。负 P 直接报告下界越限；函数计算中将曲线参数取非负不改变原快照。绝对 Q 界本身还与 S 求交集。

其他设备按各自 P/Q 权限和容量圆检查。PV 无调 Q 权限时 Q 上下界为 0；储能停用时 P/Q 权限为 0，仍保留其铭牌 S，不把停用解释成未知或零额定容量。SVG 的 P 为 0，Q 同时受声明的有符号区间、S 和现有控制器限额约束。

容差使用 `NetworkSecurityLimits.comparison_tolerance`，逐量用于 MW、Mvar、MVA 的数值比较。它不扩大工程能力或替代跟踪误差指标。结果逐资源列出 `P_MIN/P_MAX/Q_MIN/Q_MAX/S_MAX/WIND_Q_CAPABILITY` 及原值和限制值；不裁剪、重分配或修改 P/Q。

实现入口：`power_flow_comparison.device_capability_violations`；风机曲线交集只调用资源契约 `limit_at(P)`，不复制公式。分钟评价器和固定工作点对照共享这一个检查器。

## 能力完整性与候选采用

当前单网与集群经 `bootstrap/adapters/single_model.py` 装配设备模型：各风机分别保留自身比例限制，SVG 分别传递有符号的有效 Q 下限与上限。集群设备区间认证逐项检查 P/Q、S、响应和能量约束。旧 `device_control._network_device_states` 及其对称截断已经随旧执行器删除，见 [ADR 0058](../architecture/decisions/0058-retire-legacy-device-executor.md)。

以下候选快照语义属于保留的独立评价规则及历史控制模型，不能替代当前控制器的完整区间与后续可行性认证。

设备跟踪流程强制 `require_device_capabilities=True`。每个设备都必须具有 P/Q 上下界与 S；风机还必须具有曲线对象。缺失曲线不能等同于“明确声明不限制 kP”。缺项返回 `invalid_input`、设备能力标记 `None`，候选不得采用。

有功候选使用候选 P 和本次候选前的原 Q。快照适配器改变候选 P 或原 Q 时，试算无效，不能通过先削减 Q 取得有功采用资格。设备能力通过后，仍需独立 AC 校核有效、电压及线路安全、PCC 上下界满足、目标有功误差严格改善，并满足现有控制许可。

候选记录 `is_actual=false`；失败只拒绝试算，不提交候选命令/状态，不将试算越限送入实际保护闭锁。此前实际工作点本身不安全时，原实际保护逻辑仍生效。

## 解析反例及验证

风机原状态 P=2、Q=0.57、k=0.30，满足 0.57≤0.60；候选 P=1.8，Q 仍为 0.57，此时 0.57>0.54，必须拒绝。

独立两母线算例中，两点 PCC 受电分别为 1.5002250675202564 MW 和 1.7002890982934202 MW，均满足网络安全要求。以后一数值为目标，候选确实改善有功误差，但新检查明确报告 `WIND_Q_CAPABILITY`。另一个单周期输入验证候选被拒绝、原 P/状态保留、试算不引发实际闭锁；Q=0.53 的合法候选仍可采用。

验证入口：

- `tests/integration/control/test_active_capability.py`：上述固定点与单周期反例，正负 Q、边界、容量圆、绝对 Q、多资源 ID、缺失能力及快照不变性。
- `tests/contracts/power_flow/test_comparison_capability.py`：旧输入、新曲线版本、序列化、嵌套未知字段、生成模式一致性。
- `tests/workflows/test_device_capability_policy.py`：执行结果版本的历史读取与往返。
- 既有资源能力、储能候选、有功分配及 A1 无功规划回归。

## 兼容与适用边界

固定点文件 `fixed-device-comparison-v1` 继续可读；新增风机曲线须声明 `fixed-device-comparison-v2`，v1 携带非空曲线会被拒绝。模式由 `tools/export_comparison_contract.py` 从权威类型生成；物理与跨字段版本约束仍在运行时校验。旧的严格读取器不能读取新字段，需要先升级读取器。

分钟记录 `network_context.device_capability_version` 和新集群结果 `policy.device_capability_version` 标明 v2；历史执行策略缺失此字段时保持 `None`，不补造历史校核证据。固定点报告也记录输入和检查器版本、能力完整性。

独立调用 `MinuteNetworkEvaluator` 默认保留旧的部分信息评价模式；这种模式仅检查已提供的边界，不能作为本次候选采用证据。控制执行器强制完整模式，调用者传入旧配置也不能关闭该要求。

本检查证明给定工作点满足已声明设备能力；不证明完整 P/Q 过渡轨迹动态可达，不证明计划全局最优，也不修复 A3 的初态裁剪问题。后续无功调节不能追认先前候选可采用。停用设备零权限、容量与控制比例均来自已有运行设置，不新增控制权限。

## 与交底书 V2 的对应

V2 中“风机 P 改变导致的 Q/P 能力变化一并检查”现在对应采用之前的明确设备校核。可用于后续修订的技术表述：对每个有功候选，固定候选形成前的无功状态，以候选有功重新评价各风机比例能力、绝对无功能力及视在功率能力的交集；信息不完整或任一限制越限时拒绝该候选；通过设备和网络校核且改善有功误差后方可提交。

原始 DOCX 未修改。该表述仅对应本次算法实现及验证，不构成专利授权或新颖性结论。
