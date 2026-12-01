# 研究运行与归档

责任方：仿真研究维护负责人；替代评审：项目技术负责人。

公开边界为 `api`、`contracts`。工作流注入计算回调与 `StudyArchive`，不导入服务、求解器、算例构造器或其他模块私有实现。单次运行保留返回对象身份，计算完成与证据认证分别记录；批量逐项隔离异常，存在失败或未认证项即返回 false。中断传播，不自动重试。调用同步、单写入，不修改请求。

本地文件适配器由装配根创建：独占创建目录，拒绝覆盖已有运行；每个 JSON 先写临时文件，再原子替换。`study.json` 的 `status=completed` 才发布完整单次结果，`certified` 独立表示计算提供方的认证结论。失败保留原异常类型和消息，不改变原结果/算法身份。`batch.json` 最后发布汇总，不存在汇总表示批量未完整结束。目录名是批内序号，不是模型或全局运行身份；完整请求存于各自的 `request.json`。

已有命令兼容入口是 `bootstrap.adapters.cluster_study`，只装配当前共享服务和归档端口。非法场景、非法或超限批量输入在创建输出前拒绝。默认输入上限为 1 MiB、64 项，可由调用方显式传入 `ClusterBatchLimits`；每项仍使用原请求的求解配置。该边界属于离线研究，没有设备写能力。

兼容：继续输出完整 `result.json`、可用时的 `cluster_execution.json`；新增归档标志模式版本为 1。旧结果无标志不被自动赋予当前运行或认证身份。存量结果读取仍按其原契约，不就地改写。新增破坏性格式须显式迁移并保留原件。故障诊断文件为本地受控研究材料，不作为可公开返回的 HTTP 错误。

归档元数据的权威类型为本包 `contracts` 中的 `StudyPublication`、`StudyFailure`、`StudyBatchManifest`。运行 `python -m tools.generate_study_archive_schemas --check` 检查 `contracts/schemas/study-execution/v1/` 生成快照。请求记录只保证原请求可追溯；额外注入的 `input_case` 不是本批新增的可恢复台账格式，调用方仍须保留其来源和参数，不能仅凭 request.json 宣称完整重建。

验证：`tests/workflows/test_study_execution.py` 覆盖错误传播、批量继续、部分发布和覆盖拒绝；`tests/integration/service/test_cluster_authority.py` 验证真实服务边界的请求、拒绝证据及序列化。决策见 [ADR-0070](../../../../docs/architecture/decisions/0070-study-execution-boundary.md)。
