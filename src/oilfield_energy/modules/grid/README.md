# 电网台账与拓扑

本模块拥有母线、支路、开关、主变分接、固定并联补偿、运行方式与故障场景的台账契约。`contracts` 定义源数据、已解析拓扑及就绪状态。`api` 提供 `assess_network_model` 和 `assess_n_minus_one`，按已声明的运行方式解析投运对象，并报告当前平衡正序径向求解器是否可以接收。台账拓扑就绪与潮流求解、限值校核分别判定。

接口保留母线和支路身份，独立报告台账是否获现场批准。支路阻抗、变比使用标幺值，容量使用 MVA，固定并联补偿使用 Mvar。缺失引用、不支持的相位模型、孤岛或非径向接线保留可定位的阻断原因。计算接收显式输入，不读取文件或修改台账。数值与现场适用假设见[延安参考网络说明](../../../../docs/modeling/yanan-reference-network.md)。

`api.build_legacy_network_model_v2` 保留旧径向线表的合成来源标记。`api.validate_legacy_network_alignment` 在现行求解器使用旧线表前核对母线、PCC、容量和支路参数，现场输入仍以台账为权威。旧 `oilfield_energy.network_model` 转导出相同类型及函数。模块无其他业务依赖，维护与评审角色见[模块登记](../../../../docs/architecture/modules.toml)。

使用 `tests/test_network_model.py` 验证拓扑、变比与固定补偿，使用 `tests/integration/power_flow/test_network_repairs.py` 和 `tests/integration/studies/test_yanan_reference_data.py` 验证使用方。
