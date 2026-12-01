# 离线公平基线实验

`assess_observations` 独立评价全部已记录节点，`paper_run_metrics(..., assessment=...)` 输出v4；`run_summary` 与成对指标按完整独立运行统计。原期限、首次通过、占用与新接纳可用率、三类共同成功成本分别报告。计算实验复用共同成功子集算法；实际约束裕度来自观测与权威模型。见 [ADR 0084](../../../../docs/architecture/decisions/0084-paper-observation-reporting.md)及 `tests/workflows/test_paper_observation.py`。

模型、计量、版本与实施清单见[公平基线实现说明](../../../../docs/modeling/Fair_Baseline_Implementation.md)。新增核心代码使用严格类型检查。结果保留秒级状态与潮流样本；CLI自动回放后生成评价摘要。

论文工作以[最终实验方案](../../../../docs/油田多微电网论文_基线与算例实验方案.html#paper-objective)为统一依据；正式合成数据和最终验收范围在该方案维护。本README描述现有模块能力，不以当前案例子集作为论文完成标准。

负责新合同下的原截止完整调用/返回检查、外部任务账本、共同对象和结果评价。公开入口为 `api` 和 `contracts`，装配位于 `bootstrap/baseline_study.py`；SCIP只在适配器中使用。维护与依赖见 [ADR 0075](../../../../docs/architecture/decisions/0075-fair-baseline-study.md)。

`P-common`、`B1-common`、`B2-common`、`B3-common` 是显式有限命令前缀库下的研究版本。每个前缀追加同一启发式物理终端尾部。P与B3逐任务证明完整调用及共同返回；B1保留基本功率/能量/容量目标；B2撤去截止条件，保留安全终端并允许修正候选。库内最优不等于连续非凸原问题全局最优，搜索失败不是物理不可行。闭环各方法拥有自己的状态和保留路径。

`CandidateProvider`只收到当前状态、当前观察及已释放任务。使用`--planner-recipe`可装配真实含网络ADMM、严格交流落实和联合参考恢复，绕开旧任务采用过滤。四种方法均承担相同规则的候选生成并用其首步扩库，后续仍由共同终端尾部构造。预测域与价格是已声明信息；实际未来输入只由运行器读取。无配方的首前缀仍是显式测试候选。

当前命令：`python -m oilfield_energy.entrypoints.baseline_study INPUT.json --output NEW_DIRECTORY`。输入必须是 `StudyInput`，输出目录必须不存在。`--unavailable-minutes 1 2` 只中断新候选/规划，不删除方法自身已验证的旧路径。每次运行记录输入、环境、动作和状态，结果 `publication_ready=false`。测试入口：`tests/workflows/test_baseline_study.py`。

外部任务不因提前恢复取消；增强承诺独立编号，超出冻结产品时记未知。当前完整判据是保守的全调用盒及共同固定返回，不对连续多次请求承诺无条件可用。未获证不记为实际违反。

共同应急 `zero_storage_hold_others_v1`：退出备用服务，储能按响应与爬坡向零制动，其他通道保持当前值；无切负荷权限，不保证能阻止越限。离线对象仍推进同一响应与能量方程，不裁剪电量。物理状态超出适用范围后仅为失效诊断轨迹，不能宣称电池能持续真实交付。绝不用于现场。

购电按采样AC的PCC实际有功积分；吞吐按解析正负功率面积积分；弃电按实际可用量减实际发电积分。网损已含在PCC购电，不二次计费。期末电量独立输出，未做库存调整的成本不能直接作为不同服务完成率的优劣排序。时间预算包含本次构造、认证及选择，旧证据读取不依赖重新优化。计算期间仿真时钟暂停；这不是E8异步实时对象试验。

当前输入/结果为v3；保留v1/v2快照，旧结果须用归档实现回放。已实现的场景、共同状态强度核验、E5调用、A1/A2见[现有实现与核验](../../../../docs/modeling/Phase_One_Acceptance.md)及[ADR 0078](../../../../docs/architecture/decisions/0078-phase-one-common-experiments.md)。统一入口`oilfield-experiments`提供`catalog / coverage / prepare / run`；旧命令继续兼容，见[操作说明](../../../../docs/guides/Paper_Experiments.md)及[ADR 0079](../../../../docs/architecture/decisions/0079-paper-experiment-organization.md)。

`storage_prefix_grid`生成预先声明的储能联合动作前缀，`audit_library`保存共同状态下所有显式前缀的检查结果。CLI的`--audit-library-only`仅审查初始状态，不运行控制器或候选生成器。网格示例为`packaged-grid-smoke.json`，范围与预算限制见[ADR 0077](../../../../docs/architecture/decisions/0077-common-prefix-grid-audit.md)。

已提供多块多通道稀疏族和独立枚举核验。正式实验仍需运行冻结覆盖/预算配置；全天、A3/A4、L1/L2、R1、独立E7对象及E8规模/实时实验的准备与实施仍有缺口，均保留在最终论文必需范围内。软件贯通不替代正式实验结论；本次组织调整不补齐其余实验能力或运行正式实验。

E5 论文相对履约评价经 `api.evaluate_service_delivery` 公开，纯读取保存的端点交付区间。控制严格认证不变，另列 1% 主阈值及三档敏感性、区域/集群归一化、接纳分母、物理认证和返回。`paper_run_metrics` 对含调用输入输出 v3；配对与绘图沿用统一入口。契约、区间算术、事件评价与统计分开维护，见 [ADR 0082](../../../../docs/architecture/decisions/0082-e5-relative-fulfillment.md)；测试为 `tests/workflows/test_service_paper_metrics.py`。

2026-11-14正式清单边界：`paper_main_cases`排除可选历史正常配置，E1必需证据对应`E1-daily-24h`。`paper_normal_reference`显式提供原正常参考配方，供按需核验及独立的E8/R1研究使用；旧`catalog`与准备入口兼容保留，不代表目录中每项都是论文必做实验。
