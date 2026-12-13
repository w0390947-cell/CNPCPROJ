"""Sample regional operating rules, network flows and energy on a shared clock."""

from collections.abc import Callable
from datetime import timedelta, timezone
from functools import lru_cache
from math import sqrt
from typing import cast

from oilfield_energy.modules.control.contracts import PlantInputs
from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    ExecutionNetworkMonitor,
    radial_point_observation,
)
from oilfield_energy.modules.power_flow.contracts import (
    ACPointObservation,
    ExecutionNetworkFinding,
    RadialEnvelope,
)
from oilfield_energy.modules.resources.contracts import MultiDeviceModel
from oilfield_energy.modules.studies.api import generate_external_cycle, sampled_energy_mwh
from oilfield_energy.modules.studies.contracts import (
    ExecutionEvent,
    ExternalCycle,
    ExternalSample,
    SecondInputPolicy,
)

from .contracts_fleet import ProfileStorage, SingleFleetProfile
from .contracts_operating import (
    OperatingEvidence,
    OperatingMinute,
    OperatingPccLimits,
    RegionalOperatingLimits,
    SvgPowerFactorEvidence,
)
from .local_pv import LocalPvController
from .local_svg import LocalSvgController, power_factor


class RegionalOperation:
    def __init__(
        self,
        study: SingleFleetProfile,
        network: RadialEnvelope,
        model: MultiDeviceModel,
        plant: PlantInputs,
        events: tuple[ExecutionEvent, ...],
        region: str | None,
        sampling: SecondInputPolicy,
        branch_ids: tuple[str, ...] = (),
        line_meter: DailyLineMeter | None = None,
        network_monitor: ExecutionNetworkMonitor | None = None,
    ) -> None:
        rules = study.local_rules
        if rules is None:
            raise ValueError("现行运行集群的所有成员均须声明运行规则")
        self.rules = rules
        self.study = study
        self.events = events
        if any(
            e.start_second % sampling.step_seconds or e.end_second % sampling.step_seconds
            for e in self.events
        ):
            raise ValueError("执行事件边界需与采样步长对齐")
        self.noise_region = region
        self.sampling = sampling
        self.model = model
        self.network = network
        self.devices = model.resources
        self.coordinates = tuple(self.network.buses.index(r.bus) for r in self.devices)
        self.rows = (*study.wind, *study.pv, *study.storage, *study.svg)
        self.reactive_setpoints: list[float] = [
            row.initial_q.value if row.initial_q else (getattr(row, "startup_mvar", None) or 0.0)
            for row in self.rows
        ]
        self.energy = {s.id: s.initial_mwh for s in study.storage}
        local_start = study.start.astimezone(timezone(timedelta(hours=8)))
        self.start_second_of_day = (
            local_start.hour * 3600 + local_start.minute * 60 + local_start.second
        )
        self.availability = {d.id: d.available_mw for d in (*study.wind, *study.pv)}
        self.plant = plant
        self.pv = tuple(i for i, r in enumerate(self.devices) if r.kind == "pv")
        self.wind = tuple(i for i, r in enumerate(self.devices) if r.kind == "wind")
        self.storage = tuple(i for i, r in enumerate(self.devices) if r.kind == "storage")
        self.svg = tuple(i for i, r in enumerate(self.devices) if r.kind == "svg")
        self.controller = LocalPvController(
            rules,
            sum(self.devices[i].p.high for i in self.pv),
            max(map(sum, study.p_load_mw)) or study.pcc_max_mw,
            study.pcc_max_mw,
        )
        self.svg_controller = LocalSvgController(network, model, study.svg, branch_ids)
        self.line_meter = line_meter
        self.network_monitor = network_monitor
        self.regional_pf_warning = 0.9 if line_meter is not None else study.min_power_factor

        @lru_cache(maxsize=32)
        def observe(p: tuple[float, ...], q: tuple[float, ...]) -> ACPointObservation:
            return radial_point_observation(
                self.network,
                p,
                q,
                branch_powers=bool(self.svg_controller.meters) or line_meter is not None,
            )

        self.observe = observe

        @lru_cache(maxsize=16)
        def regulate_svg(
            p: tuple[float, ...],
            q: tuple[float, ...],
            outputs: tuple[float, ...],
        ) -> tuple[ACPointObservation, tuple[float, ...], dict[str, SvgPowerFactorEvidence]]:
            return self.svg_controller.adjust(self.observe, p, q, outputs)

        self.regulate_svg = regulate_svg

    def storage_targets(self, elapsed_seconds: int) -> dict[str, float]:
        second = elapsed_seconds
        if self.rules.storage_schedule_clock == "daily_utc_plus_8":
            second = (self.start_second_of_day + elapsed_seconds) % 86400
        slot = second // (self.study.step_minutes * 60)
        return {key: slots[slot] for key, slots in self.rules.storage_schedule_mw.items()}

    def operating_point(
        self, sample: ExternalSample, storage_targets: dict[str, float]
    ) -> tuple[
        ACPointObservation, list[float], tuple[float, ...], float, dict[str, SvgPowerFactorEvidence]
    ]:
        available = sum(sample.available_mw[i] for i in self.pv)
        fraction = min(1.0, self.controller.cap / available) if available else 1.0
        p_load, q_load = list(sample.load_p_mw), list(sample.load_q_mvar)
        powers: list[float] = []
        reactive: list[float] = []
        hours = self.sampling.step_seconds / 3600
        for i, (device, row, bus) in enumerate(
            zip(self.devices, self.rows, self.coordinates, strict=True)
        ):
            p = 0.0
            if device.kind == "pv":
                p = fraction * sample.available_mw[i]
            elif device.kind == "wind":
                p = sample.available_mw[i]
            elif device.kind == "storage":
                storage = cast(ProfileStorage, row)
                target = storage_targets.get(row.id, 0.0)
                energy = self.energy[row.id]
                p = max(
                    -(storage.capacity_mwh - energy) / (hours * storage.eta_charge),
                    min(target, (energy - storage.minimum_mwh) * storage.eta_discharge / hours),
                )
            q = self.reactive_setpoints[i]
            q_limit = sqrt(max(0.0, device.s_mva**2 - p**2))
            if device.q_over_p is not None:
                q_limit = min(q_limit, abs(p) * device.q_over_p)
            q = max(device.q.low, -q_limit, min(device.q.high, q_limit, q))
            p_load[bus] -= p
            q_load[bus] -= q
            powers.append(p)
            reactive.append(q)
        if self.svg_controller.meters:
            flow, actual_q, svg_evidence = self.regulate_svg(
                tuple(p_load), tuple(q_load), tuple(reactive)
            )
        else:
            flow = self.observe(tuple(p_load), tuple(q_load))
            actual_q, svg_evidence = tuple(reactive), {}
        return flow, powers, actual_q, flow.pcc_p_mw - sum(p_load), svg_evidence

    def external(self, minute: int) -> ExternalCycle:
        return generate_external_cycle(
            self.plant,
            self.model,
            self.network.buses,
            minute,
            policy=self.sampling,
            availability_by_id=self.availability,
            execution_events=self.events,
            region=self.noise_region,
            hold_baseline=self.study.curve_interpolation == "hold" and self.noise_region is None,
        )

    def minute(self, minute: int) -> tuple[OperatingMinute, list[float], list[float]]:
        study, dt = self.study, self.sampling.step_seconds / 3600
        period = minute // study.step_minutes
        external = self.external(minute)
        first = external.samples[0]
        before = self.operating_point(first, self.storage_targets(external.start_second))[0]
        decision = self.controller.decide(
            minute, before.pcc_p_mw, sum(first.available_mw[i] for i in self.pv)
        )
        pcc: list[float] = []
        qcc: list[float] = []
        losses: list[float] = []
        purchases: list[float] = []
        throughput = 0.0
        min_v, max_v, loading, min_pf = float("inf"), 0.0, 0.0, 1.0
        ps = [0.0] * len(self.devices)
        qs = ps.copy()
        samples = external.samples[:-1]  # each left-hand sample owns exactly one integration step
        scheduled = dict.fromkeys(self.rules.storage_schedule_mw, 0.0)
        svg_evidence: dict[str, SvgPowerFactorEvidence] = {}
        metering: list[tuple[ACPointObservation, float]] = []
        for index, sample in enumerate(samples):
            targets = self.storage_targets(
                external.start_second + index * self.sampling.step_seconds
            )
            try:
                flow, powers, reactive, loss, svg_readings = self.operating_point(sample, targets)
                if self.network_monitor:
                    self.network_monitor.record(minute, index * self.sampling.step_seconds, flow)
            except (ValueError, ArithmeticError) as error:
                if self.network_monitor:
                    self.network_monitor.record_gap(
                        ExecutionNetworkFinding(
                            minute=minute,
                            sample_second=index * self.sampling.step_seconds,
                            reason=str(error) or "无法取得实际交流运行点",
                        )
                    )
                raise
            # Advance SVG setpoints only for an executed sample, never during a preview.
            for i in self.svg:
                self.reactive_setpoints[i] = reactive[i]
            for key, reading in svg_readings.items():
                previous = svg_evidence.get(key)
                if previous is None or (
                    reading.power_factor is not None
                    and previous.power_factor is not None
                    and reading.power_factor < previous.power_factor
                ):
                    svg_evidence[key] = reading
            for key, target in targets.items():
                scheduled[key] += target / len(samples)
            pcc.append(flow.pcc_p_mw)
            qcc.append(flow.pcc_q_mvar)
            if self.line_meter is not None:
                metering.append((flow, dt))
            imported, cycled = sampled_energy_mwh(
                flow.pcc_p_mw, (powers[i] for i in self.storage), dt
            )
            purchases.append(imported)
            throughput += cycled
            losses.append(loss * dt)
            min_v = min(min_v, min(flow.voltage_pu))
            max_v = max(max_v, max(flow.voltage_pu))
            min_pf = min(min_pf, power_factor(flow.pcc_p_mw, flow.pcc_q_mvar))
            loading = max(
                [
                    loading,
                    *(
                        max(s, r) / b.rating_mva
                        for b, s, r in zip(
                            self.network.branches,
                            flow.sending_mva,
                            flow.receiving_mva,
                            strict=True,
                        )
                    ),
                ]
            )
            for i, (p, q) in enumerate(zip(powers, reactive, strict=True)):
                ps[i] += p / len(samples)
                qs[i] += q / len(samples)
                row = self.rows[i]
                if row.id in self.energy:
                    storage = cast(ProfileStorage, row)
                    self.energy[row.id] -= dt * (
                        p / storage.eta_discharge if p > 0 else p * storage.eta_charge
                    )
        violations = tuple(
            name
            for name, breached in (
                (
                    "并网点受电",
                    min(pcc) < study.pcc_min_mw - 1e-8 or max(pcc) > study.pcc_max_mw + 1e-8,
                ),
                (
                    "母线电压",
                    min_v < study.min_voltage_pu - 1e-8 or max_v > study.max_voltage_pu + 1e-8,
                ),
                ("支路容量", loading > 1 + 1e-8),
                ("功率因数", min_pf < self.regional_pf_warning - 1e-8),
            )
            if breached
        )
        if self.network_monitor:
            self.network_monitor.finish_minute(minute)
        if self.line_meter is not None:
            self.line_meter.record(minute, metering)
        return (
            OperatingMinute(
                decision=decision,
                load_mw=sum(sum(s.load_p_mw) for s in samples) / len(samples),
                pcc_mw=sum(pcc) / len(samples),
                wind_mw=sum(ps[i] for i in self.wind),
                svg_mvar=sum(qs[i] for i in self.svg),
                svg_power_factor=svg_evidence,
                pv_used_mw=sum(ps[i] for i in self.pv),
                pv_available_mw=sum(sum(s.available_mw[i] for i in self.pv) for s in samples)
                / len(samples),
                storage_mwh=self.energy.copy(),
                storage_target_mw=scheduled,
                device_p_mw=dict(zip((r.id for r in self.rows), ps, strict=True)),
                device_q_mvar=dict(zip((r.id for r in self.rows), qs, strict=True)),
                purchased_mwh=sum(purchases),
                purchase_cost_cny=sum(purchases) * study.purchase_price[period],
                throughput_cost_cny=throughput * study.storage_throughput_cny_per_mwh,
                loss_mwh=sum(losses),
                min_voltage_pu=min_v,
                max_voltage_pu=max_v,
                max_loading_pu=loading,
                min_pf=min_pf,
                violations=violations,
            ),
            pcc,
            qcc,
        )


def simulate_local_regions(
    members: dict[str, RegionalOperation],
    sampling: SecondInputPolicy,
    import_limit: float,
    pf_limit: float,
    progress: Callable[[int], None],
) -> OperatingEvidence:
    first = next(iter(members.values())).study
    total = first.periods * first.step_minutes
    records: dict[str, list[OperatingMinute]] = {name: [] for name in members}
    violations: list[int] = []
    peak, minimum_pf, failure = None, None, None
    for minute in range(total):
        completed: dict[str, tuple[OperatingMinute, list[float], list[float]]] = {}
        for name, member in members.items():
            try:
                completed[name] = member.minute(minute)
            except (ValueError, ArithmeticError) as exc:
                failure = f"{name} 第 {minute} 分钟无法取得运行点：{exc}"
                break
        if failure:
            break
        for name, (row, _, _) in completed.items():
            records[name].append(row)
        p = tuple(map(sum, zip(*(r[1] for r in completed.values()), strict=True)))
        q = tuple(map(sum, zip(*(r[2] for r in completed.values()), strict=True)))
        factor = min(power_factor(x, y) for x, y in zip(p, q, strict=True))
        minimum_pf = factor if minimum_pf is None else min(minimum_pf, factor)
        peak = max(p) if peak is None else max(peak, max(p))
        if len(members) > 1 and (max(p) > import_limit + 1e-8 or factor < pf_limit - 1e-8):
            violations.append(minute)
        if (minute + 1) % first.step_minutes == 0:
            progress(minute + 1)
    return OperatingEvidence(
        start=first.start.isoformat(),
        requested_minutes=total,
        sample_seconds=sampling.step_seconds,
        assumptions={name: m.study.assumptions for name, m in members.items()},
        regions=records,
        peak_import_mw=peak,
        minimum_pf=minimum_pf,
        joint_violation_minutes=violations,
        failure=failure,
        limits_by_region={
            name: RegionalOperatingLimits(
                min_import_mw=member.study.pcc_min_mw,
                max_import_mw=member.study.pcc_max_mw,
                min_power_factor=member.regional_pf_warning,
                min_voltage_pu=member.study.min_voltage_pu,
                max_voltage_pu=member.study.max_voltage_pu,
            )
            for name, member in members.items()
        },
        cluster_pcc_limits=OperatingPccLimits(max_import_mw=import_limit, min_power_factor=pf_limit)
        if len(members) > 1
        else None,
    )
