"""从已审计现场资料构建优化算例前的失效关闭边界。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from oilfield_energy.modules.measurements.contracts import (
    FieldAssetRegistry,
    LoadHistoryWorkbook,
    ShortCircuitWorkbook,
)

from ...modules.grid.contracts import NetworkModelV2
from ...workflows.field_dataset.api import assess_field_case
from ...workflows.field_dataset.contracts import (
    FieldCaseReadiness as FieldCaseReadiness,
)
from ...workflows.field_dataset.contracts import (
    FieldDataNotReadyError as FieldDataNotReadyError,
)

if TYPE_CHECKING:
    from ...workflows.field_dataset.contracts_snapshot import FieldSnapshotRequest
    from ...workflows.study_execution.contracts import FixedStateSnapshot


class FieldCaseBuilder:
    """校验资料完整性；未满足条件时绝不回退到合成拓扑。"""

    @staticmethod
    def build_fixed_snapshot(
        request: FieldSnapshotRequest, base: Path, *, demo: bool = False
    ) -> FixedStateSnapshot:
        """独立现场时刻入口；不依赖优化所需的短路审计和全天时序资料。

        request 为 FieldSnapshotRequest，base 为其量测文件所在目录。
        build() 的 ProjectCase 时序构造仍是独立的待实现任务。
        """
        from .field_snapshot import build_field_snapshot

        return build_field_snapshot(request, base, demo=demo)

    def __init__(
        self,
        registry: FieldAssetRegistry,
        short_circuit: ShortCircuitWorkbook,
        load_history: LoadHistoryWorkbook,
        *,
        network_model: NetworkModelV2 | None = None,
        operating_mode_id: str | None = None,
        engineering_units_confirmed: bool = False,
        station_mapping_confirmed: bool = False,
        pcc_semantics_confirmed: bool = False,
    ) -> None:
        self.registry = registry
        self.short_circuit = short_circuit
        self.load_history = load_history
        self.network_model = network_model
        self.operating_mode_id = operating_mode_id
        self.engineering_units_confirmed = engineering_units_confirmed
        self.station_mapping_confirmed = station_mapping_confirmed
        self.pcc_semantics_confirmed = pcc_semantics_confirmed

    def assess(self) -> FieldCaseReadiness:
        return assess_field_case(
            self.registry,
            self.short_circuit,
            self.load_history,
            network_model=self.network_model,
            operating_mode_id=self.operating_mode_id,
            engineering_units_confirmed=self.engineering_units_confirmed,
            station_mapping_confirmed=self.station_mapping_confirmed,
            pcc_semantics_confirmed=self.pcc_semantics_confirmed,
        )

    def build(self) -> NoReturn:
        """预留真实 ``ProjectCase`` 构建入口；资料不完备时明确失败。"""
        readiness = self.assess()
        readiness.require_ready()
        raise NotImplementedError("现场资料已通过前置检查，但逐母线时序映射器尚未配置。")


__all__ = ["FieldCaseBuilder", "FieldCaseReadiness", "FieldDataNotReadyError"]
