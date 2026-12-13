"""Check workbook and explicit engineering prerequisites for a field case."""

from oilfield_energy.modules.grid.api import assess_network_model
from oilfield_energy.modules.grid.contracts import NetworkModelV2
from oilfield_energy.modules.measurements.contracts import (
    FieldAssetRegistry,
    LoadHistoryWorkbook,
    ShortCircuitWorkbook,
)

from .contracts_workbook_readiness import FieldCaseReadiness


def assess_field_case(
    registry: FieldAssetRegistry,
    short_circuit: ShortCircuitWorkbook,
    load_history: LoadHistoryWorkbook,
    *,
    network_model: NetworkModelV2 | None = None,
    operating_mode_id: str | None = None,
    engineering_units_confirmed: bool = False,
    station_mapping_confirmed: bool = False,
    pcc_semantics_confirmed: bool = False,
) -> FieldCaseReadiness:
    blockers: list[str] = []
    warnings: list[str] = []
    if network_model is None:
        blockers.append("缺少可验证的NetworkModelV2逐支路台账和运行方式")
    else:
        network = assess_network_model(
            network_model,
            operating_mode_id,
            require_field_approval=True,
        )
        blockers.extend(f"网络模型阻断:{reason}" for reason in network.blockers)
        warnings.extend(network.warnings)
    if not engineering_units_confirmed:
        blockers.append("历史量测单位与倍率未确认")
    if not station_mapping_confirmed:
        blockers.append("优化资源与实际母线/馈线/场站映射未确认")
    if not pcc_semantics_confirmed:
        blockers.append("PCC/考核点位置、正负方向和功率归属未确认")
    if not short_circuit.quality.valid:
        blockers.append("母线短路工作簿存在阻断级数据问题")
    if not load_history.quality.valid:
        blockers.append("线路负荷历史存在阻断级数据问题")
    if registry.unresolved_requirements:
        warnings.extend(registry.unresolved_requirements)
    return FieldCaseReadiness(not blockers, tuple(blockers), tuple(warnings))
