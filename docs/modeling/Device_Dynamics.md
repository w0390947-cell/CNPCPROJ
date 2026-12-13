# 固定时间网格和普通储能动态模型

> 本文记录 ADR 0008 的历史模型。现行单微网和集群执行见[共享设备响应与储能能量模型](Shared_Device_Model.md)。

模型标识：`fixed-grid-storage-dynamics-v1`。适用于项目的准动态 SIL 设备模拟，
不代表现场响应时间、保护整定或电磁暂态模型。P>0 表示储能放电；P<0 表示充电。

## 时间网格

规划区间 Tp（分钟）与设备步长 Td（分钟）均须有限且为正。
仅当存在正整数 n，使 `abs(n*Td-Tp) <= 1e-8 min` 时按 n 个子步执行；
否则报错，明确不支持重采样。Td 在 TimeScaleConfig 中为正整数分钟。
例如 96 个 15 分钟点产生 1440 个一分钟区间；24 小时分为 7 或 100 个点时不能
直接进入固定一分钟执行。只运行优化的服务仍可使用这些步数。

计时采用仿真起点的相对分钟，输出时刻是区间起点；能量字段是该区间结束时的能量。
总时长为区间数乘步长，不是最后一个起点。改变步长还须满足当前控制周期和特征窗口
的现有整除要求。日内连续在线 MPC 不由该模型实现。

## 一个区间只拥有一份普通爬坡额度

设进入当前区间前的实绩为 Pprev，配置变化率 r（MW/min），则普通爬坡区间为
`[Pprev-r*Td, Pprev+r*Td]`。r 可为 0，此时普通响应保持；负数或非有限值拒绝。
既有一阶计划响应产生初步值，PCC 控制形成附加请求，二者合成 Prequest。
最终裁决不能以中间值重新分配第二份 r*Td。

区间初始能量 E0、上下界 Emin/Emax、PCS 有功容量 Pmax、效率 eta_c/eta_d 下，
物理功率下界为 `-min(Pmax, max(0,(Emax-E0)/(eta_c*dt_h)))`，
上界为 `min(Pmax, max(0,(E0-Emin)*eta_d/dt_h))`，其中 `dt_h=Td/60`。
执行层沿用 `_storage_response` 单一公式来源计算这两个端点，探测返回的候选能量
不提交；无功仍由既有逐设备能力与网络校核回路处理。

物理区间与普通爬坡区间的交集非空时，取交集中最接近 Prequest 的值。
交集为空时，取物理区间中最接近 Pprev 的端点，标记 physical_override；该步没有
“同时满足普通爬坡”的可行解，不能虚报通过。此时必须保留冲突证据，后续研究可
设计提前减速避免冲突，但不能在当前区间花费不存在的能量。

硬防倒送路径仍按既有模型执行。它可以覆盖普通响应且绕过普通爬坡，必须有明确
hard_override 证据；不得绕过 PCS 有功和能量边界。未消除的防倒送缺口继续由
hard_safety_unserved_mw 和最终网络证据表示。

以最终实际功率 P 积分：放电 `E1=E0-P*dt_h/eta_d`，充电
`E1=E0+(-P)*eta_c*dt_h`。中间候选、普通裁决和硬保护候选都用同一个 E0，只有
最终结果成为下一周期状态。没有把多次候选评估累加为多次物理积分。

## 动态证据与兼容

`StorageDynamicsRecord` 保存相对时间、前一步实际功率、普通合成请求、普通
裁决结果、最终实际功率、本步爬坡额度、普通未满足有功和两类覆盖标志。
`ordinary_unserved_mw=Prequest-Pordinary` 为有符号 MW，不等同于最终 PCC 误差，
也不是最终防倒送缺口。`ramp_compliant` 按最终相邻功率差与本步额度比较，容差
1e-9 MW，与时间网格容差分开。

导出 `storage_dynamics.json`，契约为 `StorageDynamicsTrajectory`，版本
storage-dynamics-v1；schema 由 `tools/export_control_contracts.py` 生成。
历史对象没有记录时明确为未评估。层级摘要中的 storage_ordinary_ramp_passed
要求证据完整且所有超限均有物理冲突或硬覆盖解释；它不表示所有步骤的实际爬坡
均合规，必须结合物理覆盖/硬覆盖计数和逐步 ramp_compliant 阅读。

已有 minute-execution-v2 保持兼容。网络校核通过只证明所检查的运行点约束，不
证明时间轴、相邻状态变化率或真实现场性能。

## 工程参考与测试

MathWorks 的 [Rate Limiter](https://www.mathworks.com/help/simulink/slref/ratelimiter.html)
以当前请求与上一步输出及两者时间差定义限速；[多采样周期说明](https://www.mathworks.com/help/simulink/ug/managing-sample-times-in-systems.html)
说明固定步长应能整除各离散周期。检索日期 2026-09-17。这里只借鉴时间离散与
限速定义，不要求使用 Simulink，也不把参考文档作为甲方定值来源。

验证入口：`tests/unit/control/test_dynamics.py`、
`tests/integration/control/test_device_dynamics.py`、`tests/test_cluster_rolling.py`。
原始反例与审计工具见 `artifacts/audit_20260917/item07/审计记录.md` 和
`tools/verify_timescale_audit.py`。
