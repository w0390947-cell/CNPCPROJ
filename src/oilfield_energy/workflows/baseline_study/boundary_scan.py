# pyright: strict
"""Independent one-second observations for every predeclared E6 boundary case."""

from hashlib import sha256
from itertools import product
from math import sqrt
from typing import Literal

from oilfield_energy.modules.resources.api import point_box, validation_device_path
from oilfield_energy.modules.resources.contracts import ValidationObjectSettings
from oilfield_energy.modules.power_flow.api import independent_ac_observation
from oilfield_energy.workflows.cluster_execution.api import (
    bind_cluster_domain,
    cluster_model_at,
)
from .contracts import StudyInput, Frame, Decision, ObjectSample
from .contracts_boundary import (
    NetworkBoundaryScan,
    NetworkBoundaryResult,
    BoundaryScanCase,
    BoundaryMargins,
)
from .checks import trial_step
from .plant import advance_object


def margins(study: StudyInput, sample: ObjectSample) -> BoundaryMargins:
    voltage: list[float] = []
    branch: list[float] = []
    pcc: list[float] = []
    pf: list[float] = []
    energies: list[float] = []
    p, q = 0.0, 0.0
    unknown = any(n is None for n in sample.networks)
    for r, state, network in zip(
        study.domain.regions, sample.states, sample.networks, strict=True
    ):
        energies.extend(
            (
                state.energy_mwh - r.devices.energy_mwh.low,
                r.devices.energy_mwh.high - state.energy_mwh,
            )
        )
        if network is None:
            continue
        n = r.network
        voltage.extend(
            (
                min(network.voltage_pu) - n.voltage_min_pu,
                n.voltage_max_pu - max(network.voltage_pu),
            )
        )
        branch.extend(
            line.rating_mva - max(a, b)
            for line, a, b in zip(
                n.branches, network.sending_mva, network.receiving_mva, strict=True
            )
        )
        pcc.extend((network.pcc_p_mw - n.pcc_min_mw, n.pcc_max_mw - network.pcc_p_mw))
        pf.append(
            max(0.0, network.pcc_p_mw) * sqrt(1 - n.pf_min**2)
            - abs(network.pcc_q_mvar) * n.pf_min
        )
        p += network.pcc_p_mw
        q += network.pcc_q_mvar
    return BoundaryMargins(
        second=sample.second,
        voltage_pu=None if unknown else min(voltage),
        branch_mva=None if unknown or not branch else min(branch),
        regional_pcc_mw=None if unknown else min(pcc),
        regional_pf_mw=None if unknown else min(pf),
        cluster_import_mw=None if unknown else min(p, study.domain.import_limit_mw - p),
        cluster_pf_mw=None
        if unknown
        else max(0.0, p) * sqrt(1 - study.domain.pf_target**2)
        - abs(q) * study.domain.pf_target,
        energy_mwh=min(energies),
        ac_unknown=unknown,
    )


def network_violated(sample: BoundaryMargins) -> bool:
    return any(
        x is not None and x < -1e-6
        for x in (
            sample.voltage_pu,
            sample.branch_mva,
            sample.regional_pcc_mw,
            sample.regional_pf_mw,
            sample.cluster_import_mw,
            sample.cluster_pf_mw,
        )
    )


def scan_network_boundary(
    study: StudyInput, frame: Frame, scan: NetworkBoundaryScan
) -> NetworkBoundaryResult:
    n = len(study.domain.regions)
    if (
        not 0 <= frame.minute < len(study.observations)
        or frame.observed != study.observations[frame.minute]
    ):
        raise ValueError(
            "boundary scan must use the declared actual input at its clock"
        )
    if (
        len(frame.states) != n
        or any(len(p) != n for p in scan.reactive_patterns)
        or any(len(c) != n for c in scan.commands)
    ):
        raise ValueError("boundary scan regional axes differ")
    if any(
        not any(x.kind in scan.reactive_resource_kinds for x in r.devices.resources)
        for r in study.domain.regions
    ):
        raise ValueError("reactive resource selection is absent in a region")
    rows: list[BoundaryScanCase] = []
    for factors in product(
        scan.branch_rating_factors,
        scan.cluster_import_factors,
        scan.power_factors,
        scan.reactive_patterns,
        range(len(scan.commands)),
    ):
        branch_factor, import_factor, power_factor, reactive, command_index = factors
        regions = tuple(
            r.model_copy(
                update={
                    "network": r.network.model_copy(
                        update={
                            "branches": tuple(
                                b.model_copy(
                                    update={"rating_mva": b.rating_mva * branch_factor}
                                )
                                for b in r.network.branches
                            ),
                            "pf_min": power_factor,
                        }
                    )
                }
            )
            for r in study.domain.regions
        )
        domain = bind_cluster_domain(
            study.domain.model_copy(
                update={
                    "regions": regions,
                    "import_limit_mw": study.domain.import_limit_mw * import_factor,
                    "pf_target": power_factor,
                }
            )
        )
        local = study.model_copy(
            update={
                "domain": domain,
                "settings": study.settings.model_copy(update={"sampling_seconds": 1}),
            }
        )
        commands = tuple(
            u.model_copy(
                update={
                    "q_mvar": tuple(
                        (f * x.q.high if f >= 0 else -f * x.q.low)
                        if x.kind in scan.reactive_resource_kinds
                        else q
                        for x, q in zip(r.devices.resources, u.q_mvar, strict=True)
                    )
                }
            )
            for u, r, f in zip(
                scan.commands[command_index], regions, reactive, strict=True
            )
        )
        statuses: list[Literal["passed", "unknown"]] = []
        reasons: list[str] = []
        for profile in ("full", "A2-N"):
            try:
                trial_step(
                    domain,
                    tuple(point_box(s) for s in frame.states),
                    commands,
                    frame.minute,
                    profile,
                )
            except ValueError as exc:
                statuses.append("unknown")
                reasons.append(str(exc))
            else:
                statuses.append("passed")
                reasons.append("")
        paths = tuple(
            validation_device_path(
                cluster_model_at(r, frame.minute), s, u, ValidationObjectSettings()
            )
            for r, s, u in zip(regions, frame.states, commands, strict=True)
        )
        decision = Decision(
            method="P-common",
            minute=frame.minute,
            command=commands,
            source="economic",
            elapsed_seconds=0,
            library_id="boundary-diagnostic-only",
            options_built=0,
        )
        observed = advance_object(
            local,
            frame,
            decision,
            validation_paths=paths,
            network_observer=independent_ac_observation,
        )
        samples = tuple(margins(local, s) for s in observed.samples)
        endpoints = network_violated(samples[0]) or network_violated(samples[-1])
        interior = any(network_violated(s) for s in samples[1:-1])
        rows.append(
            BoundaryScanCase(
                case_id=len(rows),
                branch_rating_factor=branch_factor,
                cluster_import_factor=import_factor,
                power_factor=power_factor,
                reactive_pattern=reactive,
                command_index=command_index,
                executed_commands=commands,
                full_check=statuses[0],
                endpoint_check=statuses[1],
                full_reason=reasons[0],
                endpoint_reason=reasons[1],
                observations=samples,
                initial_network_violated=network_violated(samples[0]),
                endpoints_network_violated=endpoints,
                interior_network_violated=interior,
                endpoint_accepted_interior_counterexample=statuses[1] == "passed"
                and not endpoints
                and interior,
            )
        )
    return NetworkBoundaryResult(
        input_sha256=sha256(study.model_dump_json().encode()).hexdigest(),
        frame_sha256=sha256(frame.model_dump_json().encode()).hexdigest(),
        scan=scan,
        cases=tuple(rows),
        sampled_counterexamples=sum(
            r.endpoint_accepted_interior_counterexample for r in rows
        ),
        unknown_ac_cases=sum(any(s.ac_unknown for s in r.observations) for r in rows),
    )
