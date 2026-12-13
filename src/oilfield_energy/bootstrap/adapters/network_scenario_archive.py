"""Write fixed-network study evidence using the existing v2 JSON and CSV formats."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, fields
from datetime import date, time
from math import isfinite
from pathlib import Path
from typing import cast

import numpy as np

from oilfield_energy.modules.grid.contracts import NetworkModelV2
from oilfield_energy.modules.power_flow.api import operating_point_input_reasons
from oilfield_energy.modules.power_flow.contracts import (
    BranchFlowResult,
    BusFlowResult,
    NetworkOperatingPoint,
    ScenarioStatus,
)
from oilfield_energy.modules.studies.contracts import NetworkScenarioSummaryMetadata
from oilfield_energy.workflows.study_execution.contracts import NetworkScenarioBatch


def write_network_scenario_outputs(
    output: Path,
    batch: NetworkScenarioBatch,
    *,
    model: NetworkModelV2,
    points: Sequence[NetworkOperatingPoint],
) -> None:
    """归档数据来源、限值、输入与逐场景/逐点/逐设备结果；未知数值导出null。"""
    output.mkdir(parents=True, exist_ok=True)
    payload = asdict(batch)
    payload.update(
        NetworkScenarioSummaryMetadata(
            schema_version="network-scenarios-v2",
            inputs_valid=batch.inputs_valid,
            scope="fixed_injection_balanced_radial_static_screening",
            all_final_states_secure=batch.all_final_states_secure,
            all_immediate_states_secure=batch.all_immediate_states_secure,
            n_minus_one_coverage_complete=batch.n_minus_one_coverage_complete,
            field_acceptance_certified=False,
        ).model_dump(mode="json")
    )
    (output / "summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )

    def json_value(value: object) -> object:
        if isinstance(value, (date, time)):
            return value.isoformat()
        if isinstance(value, np.generic):
            return cast(object, value.item())
        raise TypeError(f"unsupported export value: {type(value)}")

    # 对坏快照的 NaN保留原因并转成null，使归档仍为严格JSON。
    def normalized(values: Mapping[str, float | None]) -> dict[str, float | None]:
        return {
            bus: float(value)
            if isinstance(value, (int, float, np.number))
            and not isinstance(value, bool)
            and isfinite(value)
            else None
            for bus, value in values.items()
        }

    inputs = {
        "network": asdict(model),
        "points": [
            dict(
                point_id=p.point_id,
                source=p.source,
                quality_valid=p.quality_valid,
                coherent=p.coherent,
                p_demand_mw_by_bus=normalized(p.p_demand_mw_by_bus),
                q_demand_mvar_by_bus=normalized(p.q_demand_mvar_by_bus),
                invalid_reasons=operating_point_input_reasons(
                    p, tuple(b.bus_id for b in model.buses)
                ),
            )
            for p in points
        ],
    }
    (output / "inputs.json").write_text(
        json.dumps(
            inputs,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
            default=json_value,
        ),
        encoding="utf-8",
    )
    rows: list[dict[str, object]] = []
    buses: list[dict[str, object]] = []
    branches: list[dict[str, object]] = []
    for result in batch.results:
        for stage in result.stages:
            for sample in stage.points:
                key = dict(
                    scenario_id=result.scenario.scenario_id,
                    stage=stage.stage,
                    operating_mode_id=stage.operating_mode_id,
                    contingency_id=stage.contingency_id,
                    point_id=sample.point_id,
                )
                rows.append(
                    dict(
                        key,
                        status=sample.status.value,
                        pcc_import_mw=sample.pcc_import_mw,
                        pcc_reactive_mvar=sample.pcc_reactive_mvar,
                        loss_mw=sample.loss_mw,
                        reasons=";".join(sample.reasons),
                        violations=";".join(f"{v.code}:{v.asset_id}" for v in sample.violations),
                    )
                )
                buses.extend(dict(key, **asdict(item)) for item in sample.buses)
                branches.extend(dict(key, **asdict(item)) for item in sample.branches)
            if not stage.points or stage.topology_status in (
                ScenarioStatus.ISLANDED,
                ScenarioStatus.UNSUPPORTED,
            ):
                rows.append(
                    dict(
                        scenario_id=result.scenario.scenario_id,
                        stage=stage.stage,
                        operating_mode_id=stage.operating_mode_id,
                        contingency_id=stage.contingency_id,
                        point_id=None,
                        status=(stage.topology_status or stage.status).value,
                        pcc_import_mw=None,
                        pcc_reactive_mvar=None,
                        loss_mw=None,
                        reasons=";".join(stage.reasons),
                        violations="",
                    )
                )
        if not result.stages:
            rows.append(
                dict(
                    scenario_id=result.scenario.scenario_id,
                    stage="not_evaluated",
                    operating_mode_id=result.scenario.operating_mode_id,
                    contingency_id=result.scenario.contingency_id,
                    point_id=None,
                    status=result.status.value,
                    pcc_import_mw=None,
                    pcc_reactive_mvar=None,
                    loss_mw=None,
                    reasons=";".join(result.reasons),
                    violations="",
                )
            )
    key_fields = ["scenario_id", "stage", "operating_mode_id", "contingency_id", "point_id"]
    for filename, values, field_names in (
        (
            "points.csv",
            rows,
            key_fields
            + ["status", "pcc_import_mw", "pcc_reactive_mvar", "loss_mw", "reasons", "violations"],
        ),
        ("buses.csv", buses, key_fields + [field.name for field in fields(BusFlowResult)]),
        ("branches.csv", branches, key_fields + [field.name for field in fields(BranchFlowResult)]),
    ):
        with (output / filename).open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=field_names)
            writer.writeheader()
            writer.writerows(values)
