# 进程和协议入口

本包包含 CLI、worker 和 HTTP 处理器。启动文件负责调用装配根及管理生命周期；普通处理器接收注入的用例，仅负责协议解析、权限衔接和结果映射。

论文实验首选`oilfield-experiments`（模块入口`experiments`），使用说明见[实验入口指南](../../../docs/guides/Paper_Experiments.md)。既有`phase_one`启动入口保留兼容；新旧启动文件均不实现实验规则。

启动文件与普通处理器在[模块登记](../../../docs/architecture/modules.toml)中分别登记，不能借启动权限在每次请求中选择求解器或创建完整服务。业务规则、设备响应和失败恢复不得在不同入口复制。

维护角色和允许依赖以该登记为准。已发布命令、参数和响应按项目兼容规则演进；仍在顶层的旧 CLI/HTTP 入口由迁移计划处理。验证入口为 `tests/architecture/`、相关 HTTP 测试和干净安装的命令入口验证；退出码不能单独代表物理安全或现场完成。

`simulation_http` 通过类型化作业与研究结果读取端口处理仿真 HTTP、WebSocket 与归档读取。进程启动位置注入真实依赖并负责关闭。接口生成快照由 `tools.export_economic_contracts` 核对。入口测试覆盖状态、权限、取消、保留和旧结果。
