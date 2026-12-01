# 作业协议的历史结果夹具

`historical-single-result.json` 是既有 `web/frontend/tests/fixtures/synthetic-single-result.json` 的冻结字节快照，SHA-256 为 `81b01ab8f3838c5f1a125ccbbd59eabfab23b8d52672442febb9cf0837f03612`。它由项目现有合成数据生成，原时间为 2026-10-07，结果模式 2.0.0，2 个输入节点。保留原模型、算法、数据集和失败/通过字段，不改成当前模型身份，不作为新物理模型的正确性依据。

用途是测试真实子进程的会话持久化、进度、队列、取消、失败恢复和历史只读解析。`tests/support/session_worker.py` 显式注入该固定计算返回值，仍调用生产 `job_worker.run_session` 完成实际协议；相关请求采用与夹具一致的 `steps=2`。较长请求用于阻塞/撤销实验。该替身没有数值求解或当前安全认证能力，不能替代服务与求解器的真实集成测试。

此文件是独立历史样本，不随前端夹具自动更新。后续若需要不同版本，保留原件并新增有来源的样本。
