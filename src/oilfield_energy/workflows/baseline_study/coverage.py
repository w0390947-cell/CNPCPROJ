# pyright: strict
"""Final-paper requirements mapped to current capabilities, not runtime evidence.

Maintain this inventory when implementation changes. The specification owns the
research requirements; this module owns their executable capability mapping.
"""

from .catalog import experiment_catalog
from .contracts_catalog import Claim, ExperimentCoverage, PaperCoverage
from .contracts_experiment import Profile


def paper_coverage(claims: tuple[Claim, ...] = ()) -> PaperCoverage:
    extensions: tuple[tuple[Claim, str, str], ...] = (
        ("large-regional-network", "单区域33/69节点", "缺少完整网络输入及规模比较"),
        ("flexibility-domain-superiority", "Cui灵活域专项", "缺少同模型文献专项实现"),
        ("risk-precision", "更高精度随机风险", "须按声明精度确定额外独立样本量"),
    )
    known_claims: set[Claim] = {c for c, _, _ in extensions}
    if len(set(claims)) != len(claims) or set(claims) - known_claims:
        raise ValueError("unknown or duplicate paper claim")
    catalog = experiment_catalog()
    cases = {
        e: tuple(c.case_id for c in catalog if c.experiment == e)
        for e in ("E1", "E2", "E3", "E4", "E5")
    }
    # The executable catalog retains optional historical preparation entries.
    # Required E1 evidence comes from the daily recipe in paper_main_cases.
    cases["E1"] = ("E1-daily-24h",)
    rows = [
        ExperimentCoverage(
            requirement_id="E0",
            title="共同模型、任务和基线核验",
            implementation="partial",
            gaps=(
                "分项执行清单及请求已装配（docs/guides/E0_Execution_Checklist.md）；"
                "当前版本的完整执行与验收待完成；L2按已确认的原式诊断及适配范围验收，原训练和原趋势另列未复现；"
                "已有R1、基线和软件核验入口不等于E0整项通过",
            ),
        ),
        ExperimentCoverage(
            requirement_id="E1",
            title="全天正常运行共同对照",
            implementation="partial",
            case_ids=cases["E1"],
            gaps=("已接入全天/跨日合成装配及单次配对汇总；完整闭环软件与数值验收尚未完成",),
        ),
        ExperimentCoverage(
            requirement_id="E2",
            title="恢复期限与网络边界",
            implementation="partial",
            case_ids=cases["E2"],
            gaps=("已有1500项期限×幅值×种子×网络请求及初能量配方；边界数值验收尚未完成",),
        ),
        ExperimentCoverage(
            requirement_id="E3",
            title="重规划、发布与原期限",
            implementation="partial",
            case_ids=cases["E3"],
            gaps=("已有事件案例；完整预测发布规则、正式配置及配对统计尚待核验",),
        ),
        ExperimentCoverage(
            requirement_id="E4",
            title="候选失效与计算中断",
            implementation="partial",
            case_ids=cases["E4"],
            gaps=(
                "已接通300项候选中断/真实预算窗口配置、三种启动方式与回放；正式完整故障矩阵及各方法保证持续时间仍待实测",
            ),
        ),
        ExperimentCoverage(
            requirement_id="E5",
            title="调用、返回与再次接纳",
            implementation="partial",
            case_ids=cases["E5"],
            gaps=("已有40项因果请求配置及共同状态检查；完整服务矩阵数值验收尚未完成",),
        ),
        ExperimentCoverage(
            requirement_id="E6",
            title="模块消融与区间风险",
            implementation="partial",
            case_ids=cases["E2"] + cases["E3"],
            profiles=("A1", "A2-E", "A2-N", "A2-EN"),
            gaps=(
                "已有A1—A4配置及预声明网络边界扫描入口；完整边界数值扫描和A3/A4实际触发验收未完成",
            ),
        ),
        ExperimentCoverage(
            requirement_id="E7",
            title="独立对象与越域",
            implementation="partial",
            gaps=(
                "已有独立积分/AC闭环、33项对象配置、步长复核及可选观测越域锁存撤回；完整边界与数值验收未完成",
            ),
        ),
        ExperimentCoverage(
            requirement_id="E8",
            title="预算、时延与规模",
            implementation="partial",
            gaps=(
                "已接通576项质量/异步配置、三种启动方式、实际数值复用及资源/配对/绘图，R1另列12项；正式多种子规模实验和性能结论仍待实测",
            ),
        ),
    ]
    for method in ("P", "B1", "B2", "B3"):
        rows.append(
            ExperimentCoverage(
                requirement_id=method,
                title=method + "论文定义与实现对应",
                implementation="partial",
                gaps=(
                    f"{method}-common按方法核对表采用共同有限内近似；已补逐分钟跟踪及P首步排除，完整数值验收未完成，不是连续MPC或原生产P复现",
                ),
            )
        )
    for requirement, title, gap in (
        (
            "L1",
            "DLR原机制及适配",
            "已接通双向DLR循环、P-L1同初始电量及停稳目标、三类网络和有限幅值网格、物理与返回路径回放；P采用披露的L1有限候选配置，正式幅值范围、统计和论文结论仍待验收",
        ),
        (
            "L2",
            "SAFCF原机制及适配",
            "已有递推解释退化、修正带标量恢复及E0最小解析/成分核验；original-point仍采用适配未来成本，原公式逐式复核、原斜率训练及原恢复趋势未完成；多储能原网络和油田AC适配另列",
        ),
        (
            "A3",
            "网络不进入经济协调",
            "已有经济协调模型开关；实际触发及必要性数值验收未完成",
        ),
        (
            "A4",
            "不使用联合参考恢复",
            "已有联合恢复禁用开关；实际触发及必要性数值验收未完成",
        ),
        (
            "R1",
            "集中式同凸模型参考",
            "已有共享模型集中式求解和小例ADMM数值核对；完整质量配置验收未完成",
        ),
    ):
        rows.append(
            ExperimentCoverage(
                requirement_id=requirement,
                title=title,
                implementation="partial",
                gaps=(gap,),
            )
        )
    ablations: tuple[tuple[str, tuple[Profile, ...]], ...] = (
        ("A1", ("A1",)),
        ("A2", ("A2-E", "A2-N", "A2-EN")),
    )
    for requirement, profiles in ablations:
        rows.append(
            ExperimentCoverage(
                requirement_id=requirement,
                title=requirement + "共同状态与闭环消融",
                implementation="partial",
                case_ids=cases["E2"] + cases["E3"],
                profiles=profiles,
                gaps=("已有软件实现与诊断；正式覆盖、有效配置和结论仍需核验",),
            )
        )
    rows.extend(
        (
            ExperimentCoverage(
                requirement_id="DATA",
                title="正式可复现合成数据",
                implementation="partial",
                gaps=(
                    "已有全天/跨日名义源、独立实验族扰动及来源归档；最终配置与发布规则验收未完成",
                ),
            ),
            ExperimentCoverage(
                requirement_id="RESULTS",
                title="统计、图表与复现材料",
                implementation="partial",
                gaps=(
                    "已接通全观测三类恢复/可用率、共同成功成本区间、实际裕度汇总、期限幅值/任务/服务/预算图及P/B归档；正式全批次图表、文献专项归档与论文结论验收仍未完成",
                ),
            ),
        )
    )
    for claim, title, gap in extensions:
        rows.append(
            ExperimentCoverage(
                requirement_id=claim,
                title=title,
                scope="conditional",
                claim=claim,
                included=claim in claims,
                implementation="not_implemented",
                gaps=(gap,),
            )
        )
    return PaperCoverage(selected_claims=claims, requirements=tuple(rows))
