# 装配根与迁移桥接

本包选择具体适配器，装配用例、工作流与运行设施，并管理生命周期；不新增物理公式、策略仲裁或安全放行判据。普通路由与业务模块不得反向调用装配根获取全局服务。

论文实验由`experiments.py`装配目录查询、覆盖管理、准备和既有运行器。公共配方在`adapters/experiment_inputs.py`，E5在服务适配器中使用真实实验身份。`phase_one.py`及旧适配器只作兼容转交，见[ADR 0079](../../../docs/architecture/decisions/0079-paper-experiment-organization.md)。

`adapters/` 中已有旧台账、求解器和服务桥接按登记迁移。桥接允许的旧依赖仅覆盖已登记范围，不能把该权限转交业务模块。旧复核期限及退出任务保留历史，不能自动续期。

维护角色及桥接清单见[模块登记](../../../docs/architecture/modules.toml)，剩余差距见[迁移计划](../../../docs/architecture/Migration_Plan.md)。这些实现由进程启动位置选择，不形成第二套长期业务入口。验证入口为 `tests/architecture/`、`tests/workflows/` 及受影响后端的集成测试；兼容性必须覆盖被桥接的请求和结果。
