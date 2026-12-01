# 仿真任务进度

负责人：前端维护负责人；复核：仿真研究维护负责人。

公开入口 `index.ts`。单微网优化与集群协调共用页头状态。任务有滚动窗口数据时，状态旁显示完成数，下一行显示窗口、仿真时段和适用的阶段说明。

阶段开始对应该阶段区间的起点，滚动窗口完成比例填充第 4 阶段区间。
百分比保留一位小数，不表示耗时比例，不估算剩余时间。
100% 要求 `succeeded` 且 `result_available`；完成不代表校核通过。
取消、失败、中断、连接不可确认时只展示最后记录，不继续描述为正在执行。
没有 `rolling` 时，单微网优化与集群协调的页头只显示简短状态。

测试：`web/frontend/tests/simulation-progress.test.mjs`、
`web/frontend/tests/components/dashboard-result-identity.test.mjs`。
