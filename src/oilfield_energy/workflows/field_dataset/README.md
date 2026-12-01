# 现场资料工作流

本工作流经 `api.FieldDatasetWorkflow` 编排捕获、计算和完整结果发布，公开数据及端口由 `contracts` 定义。读取与求解具体实现由装配边界注入，不能从工作流深导入其适配器。

输入字节先固定再验证和计算，运行使用独立身份；部分写入或失败不能发布为成功结果。原始资料、转换及输出保持来源关系；敏感资料不随源码发布。

维护角色和依赖见[模块登记](../../../../docs/architecture/modules.toml)。文件与结果格式演进必须有迁移和历史样例验证。验证入口为 `tests/workflows/test_field_dataset.py`、`tests/unit/measurements/test_dataset_capture.py` 及架构检查；资料角色与来源见 `tests/fixtures/field_dataset/README.md`。
