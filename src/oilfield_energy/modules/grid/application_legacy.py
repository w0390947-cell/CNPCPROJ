"""Project legacy radial line tables to an explicit grid model."""

from __future__ import annotations

from collections.abc import Sequence
from math import isclose
from typing import Protocol, cast

from .application import assess_network_model
from .contracts import (
    NetworkBranchKind,
    NetworkBus,
    NetworkDataProvenance,
    NetworkModelError,
    NetworkModelV2,
    NetworkOperatingMode,
    ResolvedNetwork,
    SeriesBranch,
)


class _LegacyLine(Protocol):
    name: str
    parent: str
    child: str
    r_pu: float
    x_pu: float
    s_max_mva: float


def build_legacy_network_model_v2(
    *,
    network_id: str,
    buses: Sequence[str],
    pcc_bus_id: str,
    base_mva: float,
    lines: Sequence[_LegacyLine],
) -> NetworkModelV2:
    """将已有径向 ``Line`` 列表封装成明确标记的合成 V2 台账。"""
    return NetworkModelV2(
        network_id=network_id,
        base_mva=float(base_mva),
        pcc_bus_id=pcc_bus_id,
        buses=tuple(
            NetworkBus(
                bus_id=bus, name=bus, nominal_voltage_kv=None, provenance="synthetic data.py"
            )
            for bus in buses
        ),
        branches=tuple(
            SeriesBranch(
                branch_id=line.name,
                from_bus_id=line.parent,
                to_bus_id=line.child,
                kind=NetworkBranchKind.LINE,
                r_pu=float(line.r_pu),
                x_pu=float(line.x_pu),
                s_max_mva=float(line.s_max_mva),
                provenance="synthetic data.py",
            )
            for line in lines
        ),
        operating_modes=(
            NetworkOperatingMode(
                mode_id="synthetic-normal",
                description="合成五节点正常运行方式",
                provenance="synthetic data.py",
            ),
        ),
        default_operating_mode_id="synthetic-normal",
        provenance=NetworkDataProvenance(
            source="src/oilfield_energy/data.py",
            dataset_version="synthetic-v2-adapter-1",
            synthetic=True,
        ),
    )


def validate_legacy_network_alignment(microgrid: object) -> ResolvedNetwork:
    """保证旧 ``lines`` 视图与 V2 台账完全一致后才允许当前求解器使用。

    未挂 V2 的第三方/旧测试对象会被即时封装成明确的 synthetic V2；现场构建器
    不走该兼容分支，因此不会把旧模型误当成已批准真实台账。
    """
    model: NetworkModelV2 | None = getattr(microgrid, "network_model_v2", None)
    buses = cast(Sequence[str], getattr(microgrid, "buses"))
    if model is None:
        model = build_legacy_network_model_v2(
            network_id=f"{getattr(microgrid, 'name')}-legacy-adapter",
            buses=tuple(buses),
            pcc_bus_id=getattr(microgrid, "pcc_bus"),
            base_mva=float(getattr(microgrid, "base_mva")),
            lines=tuple(cast(Sequence[_LegacyLine], getattr(microgrid, "lines"))),
        )
        mode_id = None
    else:
        mode_id = getattr(microgrid, "network_operating_mode_id", None)
    readiness = assess_network_model(model, mode_id)
    resolved = readiness.require_current_solver_ready()

    if tuple(bus.bus_id for bus in resolved.buses) != tuple(buses):
        raise NetworkModelError("legacy buses do not match resolved NetworkModelV2 buses")
    if resolved.pcc_bus_id != getattr(microgrid, "pcc_bus"):
        raise NetworkModelError("legacy PCC does not match NetworkModelV2 PCC")
    if not isclose(resolved.base_mva, float(getattr(microgrid, "base_mva")), abs_tol=1e-12):
        raise NetworkModelError("legacy base_mva does not match NetworkModelV2")

    legacy_lines = tuple(cast(Sequence[_LegacyLine], getattr(microgrid, "lines")))
    legacy_by_id = {line.name: line for line in legacy_lines}
    if len(legacy_by_id) != len(legacy_lines):
        raise NetworkModelError("legacy line ids must be unique")
    for branch in resolved.branches:
        legacy = legacy_by_id.get(branch.branch_id)
        if legacy is None:
            raise NetworkModelError(
                f"resolved NetworkModelV2 branch {branch.branch_id} is missing from legacy view"
            )
        declared = next(item for item in model.branches if item.branch_id == branch.branch_id)
        if (
            {legacy.parent, legacy.child} != {declared.from_bus_id, declared.to_bus_id}
            or not isclose(float(legacy.r_pu), declared.r_pu, abs_tol=1e-12)
            or not isclose(float(legacy.x_pu), declared.x_pu, abs_tol=1e-12)
            or not isclose(float(legacy.s_max_mva), declared.s_max_mva, abs_tol=1e-12)
        ):
            raise NetworkModelError(
                f"legacy branch {legacy.name} diverges from resolved NetworkModelV2"
            )
    return resolved
