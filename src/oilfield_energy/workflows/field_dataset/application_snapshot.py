"""Build and assess one causally aligned field state without opening source files."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import cast

from ...modules.grid.api import assess_network_model
from ...modules.grid.contracts import NetworkReadiness
from ...modules.power_flow.api import evaluate_operating_point
from ..study_execution.api import build_operating_point, device_capability_violations
from ..study_execution.contracts import BusLoadState, DeviceState, FixedStateSnapshot
from .contracts_snapshot import (
    FieldSnapshotRequest,
    MeasurementRecord,
    MeasurementSource,
    SnapshotInputError,
)

SourceReader = Callable[[MeasurementSource], Sequence[MeasurementRecord]]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SnapshotInputError(message)


def _unique(values: Iterable[str], label: str) -> None:
    values = list(values)
    _require(
        all(isinstance(cast(object, v), str) and v.strip() for v in values), f"EMPTY_ID:{label}"
    )
    _require(len(values) == len(set(values)), f"DUPLICATE:{label}")


def validate_snapshot_request(request: FieldSnapshotRequest, demo: bool) -> NetworkReadiness:
    r = request
    _require(r.schema_version == "field-snapshot-v1", "SCHEMA_VERSION_UNSUPPORTED")
    _require(
        all(x.strip() for x in (r.dataset_id, r.source, r.operating_mode_source)),
        "PROVENANCE_MISSING",
    )
    _require(r.synthetic == r.network.provenance.synthetic, "SYNTHETIC_PROVENANCE_MISMATCH")
    _require(not r.synthetic or demo, "SYNTHETIC_INPUT_REQUIRES_EXPLICIT_DEMO")
    _require(not demo or r.synthetic, "DEMO_REQUIRES_SYNTHETIC_INPUT")
    _require(
        r.inventory_complete and r.mapping_confirmed and r.metering_scopes_confirmed,
        "INVENTORY_MAPPING_OR_METERING_SCOPE_UNCONFIRMED",
    )
    for label, value in (
        ("at", r.at),
        ("mode_from", r.operating_mode_valid_from),
        ("mode_until", r.operating_mode_valid_until),
    ):
        _require(value.utcoffset() is not None, f"TIMEZONE_REQUIRED:{label}")
    _require(
        r.operating_mode_valid_from <= r.at < r.operating_mode_valid_until,
        "OPERATING_MODE_NOT_VALID_AT_TARGET",
    )
    for value in (r.max_age_seconds, r.max_skew_seconds):
        _require(
            not isinstance(value, bool) and isfinite(value) and value >= 0, "INVALID_TIME_TOLERANCE"
        )
    ready = assess_network_model(r.network, r.operating_mode_id, require_field_approval=not demo)
    _require(
        ready.ready_for_current_solver and (demo or ready.ready_for_field_case),
        "NETWORK_NOT_READY:" + ";".join(ready.blockers),
    )
    _require(
        all(b.nominal_voltage_kv is not None for b in r.network.buses),
        "BUS_NOMINAL_VOLTAGE_MISSING",
    )
    buses = {b.bus_id for b in r.network.buses}
    _unique((s.source_id for s in r.sources), "source_id")
    _unique((d.resource_id for d in r.devices), "resource_id")
    _require(
        not {d.resource_id for d in r.devices}.intersection(s.shunt_id for s in r.network.shunts),
        "DEVICE_AND_NETWORK_SHUNT_DOUBLE_COUNT",
    )
    _unique((load.load_id for load in r.loads), "load_id")
    _unique(r.zero_load_bus_ids, "zero_load_bus_ids")
    _require(all(d.bus_id in buses for d in r.devices), "DEVICE_BUS_UNKNOWN")
    _require(
        all(load.bus_id in buses and load.basis == "gross_load" for load in r.loads),
        "LOAD_BUS_OR_BASIS_INVALID",
    )
    load_buses = {load.bus_id for load in r.loads}
    _require(not load_buses.intersection(r.zero_load_bus_ids), "ZERO_AND_MEASURED_LOAD_OVERLAP")
    _require(load_buses.union(r.zero_load_bus_ids) == buses, "LOAD_BUS_COVERAGE_INCOMPLETE")
    _require(all(load.scope_members for load in r.loads), "LOAD_SCOPE_MEMBERS_MISSING")
    _unique((member for load in r.loads for member in load.scope_members), "load_scope_member")
    expected = {("device", d.resource_id, q) for d in r.devices for q in ("p", "q", "in_service")}
    expected |= {("load", load.load_id, q) for load in r.loads for q in ("p", "q")}
    expected.add(("boundary", r.network.pcc_bus_id, "voltage"))
    targets = [(p.target_kind, p.target_id, p.quantity) for p in r.points]
    _require(len(targets) == len(set(targets)), "DUPLICATE_TARGET_QUANTITY")
    _require(set(targets) == expected, "POINT_COVERAGE_MISMATCH")
    point_keys = [(p.source_id, p.point_id) for p in r.points]
    _require(len(point_keys) == len(set(point_keys)), "DUPLICATE_POINT_MAPPING")
    source_ids = {s.source_id for s in r.sources}
    for p in r.points:
        _require(bool(p.point_id.strip()) and p.source_id in source_ids, "POINT_SOURCE_UNKNOWN")
        _require(p.sample_kind == "instantaneous", "NON_INSTANTANEOUS_MEASUREMENT")
        _require(
            not isinstance(p.multiplier, bool) and isfinite(p.multiplier) and p.multiplier > 0,
            f"INVALID_MULTIPLIER:{p.point_id}",
        )
        units = {
            "p": {"W", "kW", "MW"},
            "q": {"var", "kvar", "Mvar"},
            "in_service": {"bool"},
            "voltage": {"V", "kV", "pu"},
        }
        directions = {"device": {"injection", "withdrawal"}, "load": {"consumption", "supply"}}
        allowed = (
            {"on"}
            if p.quantity == "in_service"
            else {"magnitude"}
            if p.quantity == "voltage"
            else directions[p.target_kind]
        )
        _require(
            p.unit in units[p.quantity] and p.positive_direction in allowed,
            f"UNIT_OR_DIRECTION_INVALID:{p.point_id}",
        )
        _require(p.quantity != "in_service" or p.multiplier == 1, "STATUS_MULTIPLIER_MUST_BE_ONE")
    return ready


def _timestamp(raw: object, source: MeasurementSource) -> datetime:
    try:
        if source.timestamp_format == "iso8601":
            result = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        elif source.timestamp_format == "excel1900":
            value = float(cast(float | str, raw))
            _require(isfinite(value) and value >= 61, "INVALID_EXCEL_DATE")
            result = datetime(1899, 12, 30) + timedelta(days=value)
        else:
            result = datetime.strptime(str(raw), source.timestamp_format)
        return (
            result
            if result.utcoffset() is not None
            else result.replace(tzinfo=timezone(timedelta(minutes=source.utc_offset_minutes)))
        )
    except (ValueError, TypeError, OverflowError) as exc:
        raise SnapshotInputError(f"TIMESTAMP_INVALID:{source.source_id}:{raw}") from exc


def build_snapshot(
    request: FieldSnapshotRequest,
    read_source: SourceReader,
    *,
    demo: bool = False,
    audit: list[dict[str, object]] | None = None,
) -> FixedStateSnapshot:
    """Use latest causal sample within tolerance; a bad latest sample never falls back."""
    validate_snapshot_request(request, demo)
    audit = audit if audit is not None else []
    sources = {s.source_id: s for s in request.sources}
    tables = {s.source_id: read_source(s) for s in request.sources}
    selected: dict[tuple[str, str, str], float | bool] = {}
    times: list[datetime] = []
    for point in request.points:
        source = sources[point.source_id]
        records = [row for row in tables[point.source_id] if row["point_id"] == point.point_id]
        timed = [(_timestamp(row["raw_time"], source), row) for row in records]
        _require(
            len({at for at, _ in timed}) == len(timed),
            f"DUPLICATE_POINT_TIMESTAMP:{point.point_id}",
        )
        candidates = [(at, row) for at, row in timed if at <= request.at]
        _require(bool(candidates), f"MISSING_CAUSAL_MEASUREMENT:{point.point_id}")
        at, row = max(candidates, key=lambda pair: pair[0])
        evidence: dict[str, object] = dict(
            row,
            observed_at=at,
            target_kind=point.target_kind,
            target_id=point.target_id,
            quantity=point.quantity,
            unit=point.unit,
            multiplier=point.multiplier,
            positive_direction=point.positive_direction,
            normalized_value=None,
        )
        audit.append(evidence)
        if isinstance(row["raw_value"], float) and not isfinite(row["raw_value"]):
            evidence["raw_value"] = str(row["raw_value"])
        _require(
            (request.at - at).total_seconds() <= request.max_age_seconds,
            f"STALE_MEASUREMENT:{point.point_id}",
        )
        _require(row["quality"] == source.good_quality, f"QUALITY_NOT_GOOD:{point.point_id}")
        try:
            _require(
                point.quantity == "in_service" or not isinstance(row["raw_value"], bool),
                f"BOOLEAN_NUMERIC_VALUE:{point.point_id}",
            )
            value = float(cast(float | str, row["raw_value"]))
        except (TypeError, ValueError) as exc:
            raise SnapshotInputError(f"MEASUREMENT_NONNUMERIC:{point.point_id}") from exc
        _require(isfinite(value), f"MEASUREMENT_NONFINITE:{point.point_id}")
        if point.quantity == "in_service":
            _require(value in (0, 1), f"INVALID_DEVICE_STATUS:{point.point_id}")
            normalized = bool(value)
        else:
            scale = {
                "W": 1e-6,
                "kW": 1e-3,
                "MW": 1,
                "var": 1e-6,
                "kvar": 1e-3,
                "Mvar": 1,
                "V": 1e-3,
                "kV": 1,
                "pu": 1,
            }[point.unit]
            normalized = value * point.multiplier * scale
            if point.positive_direction in ("withdrawal", "supply"):
                normalized *= -1
            if point.quantity == "voltage" and point.unit != "pu":
                nominal = next(
                    b.nominal_voltage_kv
                    for b in request.network.buses
                    if b.bus_id == request.network.pcc_bus_id
                )
                normalized /= cast(float, nominal)
            _require(isfinite(normalized), f"CONVERSION_NONFINITE:{point.point_id}")
        evidence["normalized_value"] = normalized
        selected[point.target_kind, point.target_id, point.quantity] = normalized
        times.append(at)
    _require(
        (max(times) - min(times)).total_seconds() <= request.max_skew_seconds,
        "SNAPSHOT_NOT_COHERENT",
    )
    loads = {b.bus_id: [0.0, 0.0] for b in request.network.buses}
    for load in request.loads:
        p = selected["load", load.load_id, "p"]
        _require(p >= 0, f"GROSS_LOAD_NEGATIVE:{load.load_id}")
        loads[load.bus_id][0] += p
        loads[load.bus_id][1] += selected["load", load.load_id, "q"]
    devices = tuple(
        DeviceState(
            **asdict(d),
            p_mw=selected["device", d.resource_id, "p"],
            q_mvar=selected["device", d.resource_id, "q"],
            in_service=cast(bool, selected["device", d.resource_id, "in_service"]),
        )
        for d in request.devices
    )
    return FixedStateSnapshot(
        snapshot_id=f"{request.dataset_id}@{request.at.isoformat()}",
        at=request.at,
        source=request.source,
        load_basis="gross_bus_load",
        slack_voltage_pu=selected["boundary", request.network.pcc_bus_id, "voltage"],
        quality_valid=True,
        coherent=True,
        loads=tuple(BusLoadState(bus, *pq) for bus, pq in loads.items()),
        devices=devices,
    )


def calculate_snapshot_flow(
    request: FieldSnapshotRequest, read_source: SourceReader, *, demo: bool = False
) -> dict[str, object]:
    audit: list[dict[str, object]] = []
    report: dict[str, object] = dict(
        scope="field_fixed_snapshot_ac_power_flow",
        synthetic=request.synthetic,
        dataset_id=request.dataset_id,
        source=request.source,
        target_at=request.at,
        network_id=request.network.network_id,
        network_version=request.network.provenance.dataset_version,
        operating_mode_id=request.operating_mode_id,
        operating_mode_source=request.operating_mode_source,
        field_acceptance_certified=False,
        redispatch_performed=False,
        status="invalid_input",
        reasons=[],
        selected_measurements=audit,
        snapshot=None,
        operating_point=None,
        flow=None,
        device_violations=[],
        pcc_direction=None,
    )
    try:
        snapshot = build_snapshot(request, read_source, demo=demo, audit=audit)
        report["snapshot"] = asdict(snapshot)
        point = build_operating_point(snapshot, request.network)
        report["operating_point"] = dict(
            point_id=point.point_id,
            source=point.source,
            p_demand_mw_by_bus=dict(point.p_demand_mw_by_bus),
            q_demand_mvar_by_bus=dict(point.q_demand_mvar_by_bus),
            quality_valid=point.quality_valid,
            coherent=point.coherent,
        )
        ready = assess_network_model(
            request.network, request.operating_mode_id, require_field_approval=not demo
        )
        report["network_readiness"] = dict(
            warnings=list(ready.warnings), blockers=list(ready.blockers)
        )
        flow = evaluate_operating_point(
            ready.require_current_solver_ready(),
            point,
            request.limits,
            slack_voltage_pu=snapshot.slack_voltage_pu,
        )
        report.update(flow=asdict(flow), status=flow.status.value, reasons=list(flow.reasons))
        report["device_violations"] = device_capability_violations(
            snapshot, request.limits.comparison_tolerance
        )
        if report["status"] in ("secure", "violation"):
            if report["device_violations"]:
                report["status"] = "violation"
            p = cast(float, flow.pcc_import_mw)
            eps = request.limits.comparison_tolerance
            report["pcc_direction"] = (
                "import" if p > eps else "export" if p < -eps else "zero_exchange"
            )
    except (ValueError, OSError, OverflowError) as exc:
        report.update(status="invalid_input", reasons=[str(exc)])
    return report
