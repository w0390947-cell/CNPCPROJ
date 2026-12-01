# 论文结果图表投影

`observation_panels` 投影全观测评价和原任务时间轴；`deadline_heatmap` 接受显式网格、区分未知与未运行；`computation_plot` 按整运行显示统计区间。这里不生成备用证据，证据来自 baseline_study 的 `assess_observations`。参见 [ADR 0084](../../../../docs/architecture/decisions/0084-paper-observation-reporting.md)。

将原始实验记录转换为报告模块的绘图只读模型。`study_trace_plot` 保留同输入、不同方法的旧入口；`comparison_trace_plot` 接收 `contracts.ComparisonTrace`，逐项绑定各自输入和比较记录，要求不同版本使用共同外部条件且轨迹完整。共同条件规则由 `baseline_study.api.comparison_identity` 唯一负责。

保留未知观察和费用缺失，标明控制节点能量与采样观察的区别。调用方负责逐项重放，再归档各自输入、结果、比较记录、图表规范和制品摘要。这里不运行优化器、不改变论文成功判据。命令、兼容和验证入口见 [统一实验说明](../../../../docs/guides/Paper_Experiments.md) 与 [ADR 0081](../../../../docs/architecture/decisions/0081-ablation-comparison-provenance.md)。
