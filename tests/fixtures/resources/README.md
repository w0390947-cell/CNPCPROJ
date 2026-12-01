# 资源模型历史模式

`cluster_device_v1.schema.json` 来自迁移前 `modules/control/contracts_tube.py` 的实际类定义，由冻结源快照提取，不从迁移后的实现生成。原文件字节 SHA-256 为 `31000309509c7c098f4c45ca8de380337e1da833c3a631813e470db45ca4f37f`；恢复依据见 `docs/architecture/baselines/20261108-source-manifest.json`。

该文件只记录类型与 JSON 模式，未包含现场数据。模式不代替行为验证；数值依据由独立解析测试维护。合法契约演进时保留原件并新增对应版本夹具，不能覆盖本文件使兼容检查自动通过。
