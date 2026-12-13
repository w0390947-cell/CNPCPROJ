# 数据捕获与量测边界

本模块提供 `api.CaptureDataset` 和 `contracts`，负责固定资料字节的捕获、摘要及清单一致性验证。`api.D5000PccAdapter` 使用调用方明确提供的点号、单位、倍率、方向与新鲜度阈值归一化 PCC 量测。

离线工作簿兼容入口 `adapters.xlsx` 只读取 OOXML 中存储的值。默认限制为压缩文件 32 MiB、展开总量 128 MiB、单项 32 MiB 和 512 个 ZIP 成员。工作表须引用包内 `xl/` 项，XML 不接受文档类型声明。当前可定位的十个项目与合成工作簿中，文件最大约 5.83 MiB、展开最大约 32.34 MiB、ZIP 成员最多 22 个，均在默认范围内。

原始资料与派生结果可追溯；文件在捕获期间变化、摘要不符或非便携相对路径必须显式失败。路径值的纯校验不代表允许领域代码读取文件。业务结果不能以估计值冒充实测。

维护角色及依赖见[模块登记](../../../../docs/architecture/modules.toml)。公开字段和资料格式演进需保留兼容及历史样例验证。验证入口为 `tests/unit/measurements/test_dataset_capture.py` 和 `tests/workflows/test_field_dataset.py`；样例来源见 `tests/fixtures/field_dataset/README.md`。

`adapters.workbook_audit` 解释现行短路和线路工作簿。格式适配保留原始数值、单位缺口、时标和质量原因，异常无法转换为日期时仍逐单元格登记。是否满足工程前置条件由现场数据工作流决定。入口回归见 `tests/test_field_data.py`。
