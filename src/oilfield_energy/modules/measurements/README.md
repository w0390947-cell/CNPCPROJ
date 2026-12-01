# 数据捕获与量测边界

本模块提供 `api.CaptureDataset` 和 `contracts`，负责固定资料字节的捕获、摘要及清单一致性验证。文件读取及解码通过应用层端口注入，具体适配器不属于公开接口。

原始资料与派生结果可追溯；文件在捕获期间变化、摘要不符或非便携相对路径必须显式失败。路径值的纯校验不代表允许领域代码读取文件。业务结果不能以估计值冒充实测。

维护角色及依赖见[模块登记](../../../../docs/architecture/modules.toml)。公开字段和资料格式演进需保留兼容及历史样例验证。验证入口为 `tests/unit/measurements/test_dataset_capture.py` 和 `tests/workflows/test_field_dataset.py`；样例来源见 `tests/fixtures/field_dataset/README.md`。
