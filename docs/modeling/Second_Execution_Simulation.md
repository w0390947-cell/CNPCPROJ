# 秒级执行仿真与步长细化

适用：现行单微网 `unified-single-v8`、集群 `cluster-rolling-v6` 的离线研究执行链。模型依据：[共享设备模型](Shared_Device_Model.md)；组织决定：[ADR-0073](../architecture/decisions/0073-linear-subcycle-simulation.md)。

后续扩展：正式装配现已默认启用[原生秒级外部输入与受限执行](Native_Second_Inputs.md)。下文“末态与原执行一致”“负荷保持”和原连续路径证书适用于未提供外部轨迹的基础对照模式。新模式使用 `external-subcycle-v2`，实际末态可能不同，另存逐秒区间证明并从实际末态重新认证；规划、指令与产品时钟仍不变。细化工具已同时支持两种声明轨迹。

## 时间与模型

默认以 1 s 沿一分钟初末值定义的原线性轨迹推进 P、Q、E。每周期包含 0…60 s 共 61 个样本，绝对时间为 `start_seconds + elapsed_seconds`。规划、控制、备用请求仍以原周期更新，备用响应仍是 60 s，原 15 min 支撑与恢复期限不缩短。

每段储能能量按实际正负功率面积解析积分，并保留充放电不同效率。采样值按子区间累加，`endpoint_energy_error_mwh` 记录采用原权威末态前的能量差。最后一个状态与原执行结果完全一致。`minimum_energy_mwh`、`maximum_energy_mwh` 及 `zero_crossing_seconds` 保留网格外的内部极值事件。这里没有升级为连续一阶执行模型。

`resources.api.sample_device_path(model, initial, command, step_seconds=1.0)` 可指定细化步长，非整除时末区间缩短，精确落在控制周期末端。非法步长被拒绝，每周期最多 100000 子区间。子步不重算原响应系数、不重复应用分钟爬坡额度、不发新命令。

## 数据入口

新执行记录的 `simulation` 保存默认秒级结果，单微网一份，集群按区域顺序排列。`device.samples` 包含资源 P/Q 和储能 E；`network` 在同一时刻保存 PCC P/Q 区间、各母线电压区间、支路视在功率上界及认证状态/原因。负荷轴为网络母线 ID 顺序，状态轴为资源 ID 顺序。未认证指标可为空，不能作为零或安全通过处理。

两条研究执行控制器都调用 `studies.api.simulate_execution_path`。网络指标通过既有 AC 区间计算得到；即使输入是点，结果也可能是有宽度的数值包围，并非实测值。相邻分钟的负荷允许跳变，因此边界网络数据属于各自控制周期的一侧。现有前端分钟图表维持原展示，秒级数据在执行证据内可供分析和导出；未增加秒级动画或新图表。

连续路径证书继续承担安全放行；秒级样本不证明采样点之间的约束。新增轨迹不会改变目标接纳、后备路径、备用调用接纳或原恢复期限的业务语义。

## 步长细化与复算

`resources.api.refine_device_path(...)` 默认比较 1、0.5、0.25 s，返回各细网格轨迹、共同采样时刻 P/Q/E 最大差和各网格累计能量残差。它使用同一个已认证分钟动作，只改变数值采样网格。需要网络细化时，以对应 `step_seconds` 调用 `studies.api.simulate_execution_path`，逐时刻保留各网格网络证据；网络包围宽度不等于积分误差。

可对原始执行证据 JSON（顶层为 `domain`、`steps` 等字段，不是网页 result 包装对象）运行：

```powershell
.venv\Scripts\python.exe -m tools.verify_execution_refinement --kind single --input single-evidence.json --output artifacts/single-refinement.json
.venv\Scripts\python.exe -m tools.verify_execution_refinement --kind cluster --input cluster-evidence.json --output artifacts/cluster-refinement.json
```

复算报告按采样网格给出末端能量残差。多设备轨迹取各套储能残差的最大值。没有储能的区域该项为零，仍校验功率、无功和记录的末态。

工具记录输入 SHA-256、比较网格、样本数、有单位的容差、状态差、累计能量差及原记录末态一致性。默认能量比较容差为 `1e-12 MWh`；空执行记录不判通过。工具只验证原线性轨迹计算一致性，不重新证明原始安全证书或规划最优性，不修改历史输入。控制器回放负责重算完整证据。

独立验证见 `tests/unit/resources/test_path_sampling.py`，两条执行链验证见 `tests/workflows/test_second_execution.py`。解析解下细化差为零是预期性质，不构成设备参数已确认、现场精度提高或频率暂态仿真的证据。
