# 研究运行与归档

责任方：仿真研究维护负责人；替代评审：项目技术负责人。

公开边界为 `api`、`contracts`。工作流注入计算回调与 `StudyArchive`，不导入服务、求解器、算例构造器或其他模块私有实现。单次运行保留返回对象身份，计算完成与证据认证分别记录；批量逐项隔离异常，存在失败或未认证项即返回 false。中断传播，不自动重试。调用同步、单写入，不修改请求。

本地文件适配器由装配根创建：独占创建目录，拒绝覆盖已有运行；每个 JSON 先写临时文件，再原子替换。`study.json` 的 `status=completed` 才发布完整单次结果，`certified` 独立表示计算提供方的认证结论。失败保留原异常类型和消息，不改变原结果/算法身份。`batch.json` 最后发布汇总，不存在汇总表示批量未完整结束。目录名是批内序号，不是模型或全局运行身份；完整请求存于各自的 `request.json`。

已有命令兼容入口是 `bootstrap.adapters.cluster_study`，只装配当前共享服务和归档端口。非法场景、非法或超限批量输入在创建输出前拒绝。默认输入上限为 1 MiB、64 项，可由调用方显式传入 `ClusterBatchLimits`；每项仍使用原请求的求解配置。该边界属于离线研究，没有设备写能力。

兼容：继续输出完整 `result.json`、可用时的 `cluster_execution.json`；新增归档标志模式版本为 1。旧结果无标志不被自动赋予当前运行或认证身份。存量结果读取仍按其原契约，不就地改写。新增破坏性格式须显式迁移并保留原件。故障诊断文件为本地受控研究材料，不作为可公开返回的 HTTP 错误。

归档元数据的权威类型为本包 `contracts` 中的 `StudyPublication`、`StudyFailure`、`StudyBatchManifest`。运行 `python -m tools.generate_study_archive_schemas --check` 检查 `contracts/schemas/study-execution/v1/` 生成快照。标准请求记录保留原调用参数。显式注入的 `ProjectCase` 和 `ResearchProjectCase` 另在 `prepared_case.json` 中保存可恢复的台账和数组，并核对输入与安装源码摘要。

验证：`tests/workflows/test_study_execution.py` 覆盖错误传播、批量继续、部分发布和覆盖拒绝；`tests/integration/service/test_cluster_authority.py` 验证真实服务边界的请求、拒绝证据及序列化。决策见 [ADR-0070](../../../../docs/architecture/decisions/0070-study-execution-boundary.md)。

`minute_network` 使用同一注入映射校核实际分钟快照。旧观测、设备能力缺失和电压或容量越限按原规则记入证据。恢复联锁要求连续且时间独立的有效观测及显式重启，限额责任转移时保留更严限额。旧顶层入口保持兼容。

静态 N−1 研究同样由本包编排。`build_network_scenarios` 生成运行方式及明确登记的停运情景，`evaluate_network_scenarios` 通过 grid 与 power_flow 的公开接口评估基态、故障后和显式转供。结果保留场景和逐工况证据。启动位置选用 `bootstrap.adapters.network_scenario_archive` 写入现行 v2 JSON/CSV 契约。入口验证见 `tests/test_network_scenarios.py` 和 `tests/integration/power_flow/test_network_repairs.py`。
