# 系统边界与术语

项目维护两条离线计算链。调度仿真计算单微网和集群的计划及执行证据。现场资料流程读取原件和量测，在明确时刻校验网络、设备映射和固定注入。实际现场控制的授权、可用性及设备回执须由相应部署验证。

```mermaid
flowchart LR
    User[研究人员与工程人员]
    Web[Web 研究工作台]
    CLI[研究与资料 CLI]
    API[仿真 HTTP 入口]
    Job[受管作业与执行期限]
    Worker[独立仿真工作进程]
    Data[受控现场资料]
    Measure[量测资料捕获和质量检查]
    Workflow[仿真与研究工作流]
    Grid[台账与拓扑]
    Physics[设备、调度、潮流与控制]
    Records[已发布结果与历史归档]
    User --> Web & CLI
    Web --> API --> Job
    CLI --> Job
    Job --> Worker --> Workflow
    Data --> Measure --> Workflow
    Workflow --> Grid & Physics
    Workflow --> Records
    Records --> API
```

| 边界 | 权威入口与维护责任 |
|---|---|
| 公开 API 和前端 | `web_api` 及 `entrypoints` 负责请求、身份、状态与响应。`web/frontend/shared/api` 集中请求传输、从 OpenAPI 生成的 HTTP 操作和生成的结果类型。前端维护负责人负责页面与消费契约。 |
| 受管作业 | `job_manager` 和 `runtime` 负责提交、期限、进程及发布；工作进程调用同一仿真服务。项目技术负责人和仿真研究维护负责人共同维护。 |
| 网络台账 | `grid` 负责可识别的母线、支路、来源与运行方式。电网建模维护负责人维护台账语义与版本。 |
| 量测 | `measurements` 负责文件捕获、单位、方向、时标与质量。原始资料与固定数据集使用各自的摘要。现场数据接入维护负责人负责质量审计。 |
| 数学与运行采用 | `resources` 负责设备响应和能量，`dispatch` 负责规划，`power_flow` 负责网络方程，`control` 负责许可和仲裁。工作流串联各能力，模块维护角色见登记。 |
| 结果与档案 | `reporting` 和存储适配器投影已提交证据。历史资料通过原模式和输入摘要识别。项目技术负责人维护恢复步骤。 |

## 维护术语

| 术语 | 含义 |
|---|---|
| 微网、区域、场站 | 微网是具有 PCC 的网络与设备范围。区域是算例中的区域标识。场站表示设备归属的站点。三者可由项目台账关联。 |
| PCC 与净注入 | PCC 为公共连接点。研究输出的 PCC 受电通常以进口为正。固定工况接口接收负荷减去设备出力后的净需求，固定并联补偿仍由台账参与潮流。原始资料方向需独立校核。 |
| MW、Mvar、MWh | 分别表示有功、无功和能量。储能能量按时间轨迹积分，P/Q 端点与周期能量以各自单位保存。 |
| 规划、命令、实绩 | 规划是候选轨迹，命令是拟采用或已采用的请求，实绩来自执行状态、回执和同刻观测。电量证据按各自边界核对。 |
| 工作进程成功与工程校核结论 | 作业成功表示结果已发布。工程结论由计划、执行和安全证据确定，可以失败、未知或不适用。 |
| 算例版本、作业 ID、结果模式 | 算例版本与摘要定位输入字节，作业 ID 定位一次运行，模式版本确定读取及显示规则。 |

项目技术负责人随入口和依赖变更复核本页。依赖以机器登记为准，后端运行 `python -m tools.check_architecture`，前端安装依赖后运行 `python -m tools.check_frontend_architecture`。模型假设、安装复测及恢复记录分别见[模块登记](modules.toml)、[设备主模型](../modeling/Shared_Device_Model.md)、[构建手册](../runbooks/Build_and_Verification.md)和[归档手册](../runbooks/Local_Project_Archives.md)。
