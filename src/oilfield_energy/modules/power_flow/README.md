# 潮流与网络约束评价

本模块拥有固定输入下的潮流数值检查、功率平衡残差、网络区间包络及约束评价。公开入口为 `api` 和 `contracts`。本模块不通过重新调度改变固定输入，也不拥有设备写权限。

浮点响应建议与有证据的区间认证分别表达；不收敛、越限和未知不能互换。母线及设备轴顺序、计量边界和模型适用条件均属于输入契约。尚在顶层的 AC 潮流适配和网络台账由后续迁移处理。

维护角色、允许依赖与兼容责任见[模块登记](../../../../docs/architecture/modules.toml)。验证入口为 `tests/unit/power_flow/`、`tests/integration/power_flow/`、`tests/contracts/power_flow/`。模型条件见[闭环模型说明](../../../../docs/modeling/Shared_Device_Model.md)和[网络物理恢复](../../../../docs/modeling/Network_Physical_Recovery.md)。
