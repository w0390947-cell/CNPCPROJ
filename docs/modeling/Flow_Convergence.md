# 径向恒功率潮流的数值验收

模型标识：`balanced-radial-pq-validation-v1`。实现：`modules/power_flow`
公开数值 API；旧 `ac_power_flow.backward_forward_sweep_resolved` 负责已解析树的
迭代与旧数组输出适配。输入不得被修改。所有数组为同一母线轴的一维 float64 /
complex128，支路索引来自同一映射；R/X、V、S 使用同一系统基准的 pu。

## 方程和符号

`S_demand=P+jQ` 是净需求，P 正为用电，Q 正为感性需求，不含固定补偿。
实数非额定变比 a 在父侧，阻抗 z 在子侧；固定电容的 Qnom 正、电抗器负。

```text
I_const_power = conj(S_demand / V)
I_branch = (V_parent/a - V_child) / z
I_out[parent] += I_branch/a
I_out[child]  -= I_branch
I_out[bus]   += j Qnom_pu V_bus
residual[bus] = V_bus conj(I_out[bus]) + S_demand[bus]
```

平衡母线的注入可自由调节，因此其 residual 不进入范数；所有其他母线的 P/Q
分量分别取最大绝对值。不得以全网代数和相消代替逐点验收。残差的 I_branch
重新由电压差求得，与迭代的恒功率电流累计独立。

## 数值设置与失败

- 电压步差：默认 `1e-10 pu`；这是迭代变化判据。
- PQ 平衡：默认 `1e-8 pu`，即 `1e-8 × base_mva` MW / Mvar；独立配置和记录。
- 奇异电压保护：默认 `1e-8 pu`，不是工程电压下限；非零恒功率需求在此阈值
  以下明确失败，不能用 1 pu 或任意小电压替代。精确零需求贡献零恒功率电流。
- 最大迭代：既有默认 100 次。工程电压、容量、PCC、PF 限值在有效解后另行检查。

同时通过步差与原始 PQ 残差才可 `converged=true`。否则报告迭代上限、原方程
残差未满足或奇异电压。数值异常在场景边界转为该点 not_converged，不抹去其他
点结果。未收敛不等于一般性证明无解；两母线解析反例除外，其无解有独立证明。

raw AC 接口保持旧诊断数组以兼容优化复核，新增 `physical_values_valid` 和
`stop_reason`。失败数组只是最后迭代状态，不能参与安全认证；场景/分钟接口
不发布失败的物理功率、电压和损耗，保留可空的残差、迭代数、原因。

该模型仍只适用于平衡正序径向、固定实数变比和固定并联补偿，未增加三相、
相移或网状支持，也没有改变甲方尚未明确的现场限值。

参考：对原始 P/Q 不平衡量进行收敛验收的独立实践见
[MATPOWER 官方 newtonpf 实现](https://matpower.org/docs/ref/matpower7.1/lib/newtonpf.html)。
本项目保留前推回代算法，不照搬 Newton 后端或其默认容差。

验证：`tests/unit/power_flow/test_numerics.py`、
`tests/integration/power_flow/test_network_repairs.py`，以及审计工具的两母线解析
样例和从声明台账构造 Ybus 的 30 组独立方程对照。
