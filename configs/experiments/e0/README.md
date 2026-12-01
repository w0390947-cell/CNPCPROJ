# E0 请求与检查选择

执行说明、判定标准和归档要求见[分项清单](../../../docs/guides/E0_Execution_Checklist.md)。本目录不是正式实验结果，也不由`matrix main`自动加入E1正式比较。

- `normal-20.json`、`low-energy.json`、`deadline-17.json`、`continuation-100.json`、`service-reversal.json`：`PaperPreparation`请求，交给`paper-prepare`；使用开发种子1、质量预算3600 s，具体参数完整保存在JSON中。
- `dlr-analytic.json`：`DLRCycleRequest`，交给`dlr-cycle`，不交给准备器。
- `l2-minimal-training.json`：`SAFCFTrainingRequest`，交给`safcf-train`及L2数值测试；仅为两步理想储能解析诊断。原机制对应、最小恢复输入及证据见[L2核验说明](../../../docs/modeling/L2_E0_Mechanism_Verification.md)，适配测试通过不表示原训练复现。
- `software-checks.json`：八项职责对应的pytest选择集，只由清单的操作命令读取；文件/函数级选择会展开参数化用例，收集数随明确测试修改更新，不能固定用总数证明验收通过。
- `acceptance-template.md`：人工验收记录模板，不是生产数据契约；复制后填写，禁止将空模板当通过报告。

五份物理场景请求尚未经过完整准备及场景运行；L2两步解析诊断已有单独核验记录。保持原始失败和未知；变更配置需新版本、说明及重新冻结，不能按结果调整后覆盖。本目录不修改现有控制算法，不关闭L2原机制的未完成项。
