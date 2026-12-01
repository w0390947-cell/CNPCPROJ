# 通用数值原语

本包拥有登记的 `intervals`、`enclosures` 稳定值和通用包络原语，以及可选的执行观察协议 `observability`。观察协议只声明回调，记录和存储由任务装配层提供。数值原语与该协议均保持独立于业务模块。

储能轨迹积分已归入 `resources`；不得为方便跨模块调用而将业务公式重新放回此处。数值包围性质及舍入边界须由独立依据验证，不以类型名称代替证明。

维护角色、公开子模块及外部依赖约束见[模块登记](../../../docs/architecture/modules.toml)。公开行为变化按项目兼容规则处理。验证入口为 `tests/architecture/test_power_flow_boundaries.py` 和 `tests/unit/power_flow/test_ac_envelope.py`；数值用途见[闭环模型说明](../../../docs/modeling/Shared_Device_Model.md)。
