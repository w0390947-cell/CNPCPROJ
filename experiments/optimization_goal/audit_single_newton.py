"""Compare each native billing sample with an independent Newton AC solve."""

import argparse
import json
from dataclasses import asdict
from hashlib import file_digest, sha256
from importlib.metadata import version
from pathlib import Path

import ijson
import numpy as np
from pypower.idx_brch import PF, PT, QF, QT
from pypower.idx_bus import BS, BUS_I, BUS_TYPE, PD, QD, VM, VMAX, VMIN
from pypower.idx_gen import GEN_BUS, GEN_STATUS, MBASE, PG, QG, VG
from pypower.ppoption import ppoption
from pypower.runpf import runpf

from oilfield_energy.bootstrap.adapters.source_snapshot import source_digest
from oilfield_energy.modules.power_flow.api import radial_point_observation
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain, UnifiedStep

from .audit_cluster_native_pcc import NetworkBounds


def audit(path: Path):
    with path.open("rb") as stream:
        artifact = file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        domain = UnifiedDomain.model_validate(next(ijson.items(stream, "single_execution.unified.domain", use_float=True)))
    network = domain.network
    if not network.branches or any(b.r_pu == b.x_pu == 0 for b in network.branches):
        raise ValueError("Newton comparison requires nonzero branch impedances")
    positions = [network.buses.index(device.bus) for device in domain.devices.resources]
    # Same field conversion as the independent baseline comparator, with no
    # load aggregation across buses and fixed taps in their original direction.
    bus = np.zeros((len(network.buses), 13))
    bus[:, BUS_I] = range(len(bus))
    bus[:, BUS_TYPE] = 1
    bus[network.slack, BUS_TYPE] = 3
    bus[:, BS] = network.shunt_q_mvar
    bus[:, VM] = 1
    bus[network.slack, VM] = network.slack_voltage_pu
    bus[:, VMAX] = network.voltage_max_pu
    bus[:, VMIN] = network.voltage_min_pu
    gen = np.zeros((1, 21))
    gen[0, [GEN_BUS, VG, MBASE, GEN_STATUS]] = network.slack, network.slack_voltage_pu, network.base_mva, 1
    branch = np.array([
        [b.parent, b.child, b.r_pu, b.x_pu, 0, b.rating_mva, b.rating_mva,
         b.rating_mva, b.tap, 0, 1, -360, 360]
        for b in network.branches
    ])
    option = ppoption(OUT_ALL=0, VERBOSE=0, PF_ALG=1, PF_TOL=1e-11)
    samples = 0
    losses = 0.0
    purchase = 0.0
    bounds = NetworkBounds()
    maxima = {}
    previous = None
    with path.open("rb") as stream:
        for minute, raw in enumerate(ijson.items(stream, "single_execution.unified.steps.item", use_float=True)):
            row = UnifiedStep.model_validate(raw)
            trace = row.simulation
            if (
                row.step != minute or (previous is not None and previous != row.before)
                or trace is None or trace.failure or trace.context_id != domain.context_id
                or trace.external is None or trace.external.start_second != 60 * minute
                or trace.external.bus_ids != network.buses
                or trace.external.resource_ids != tuple(d.resource_id for d in domain.devices.resources)
                or len(trace.interval_network) != 60 or len(trace.interval_certified) != 60
                or not all(trace.interval_certified) or row.external_continuation != "certified"
                or len(trace.device.samples) != 61 or len(trace.external.samples) != 61
                or trace.device.samples[0].state != row.before or trace.device.samples[-1].state != row.after
            ):
                raise ValueError(f"native trace incomplete at minute {minute}")
            previous = row.after
            for offset, limits in enumerate(trace.interval_network):
                bounds.add(limits, network)
                load = trace.external.samples[offset]
                machine = trace.device.samples[offset]
                if machine.elapsed_seconds != offset:
                    raise ValueError("device sampling clock differs")
                state = machine.state
                p, q = np.array(load.load_p_mw), np.array(load.load_q_mvar)
                for i, node in enumerate(positions):
                    p[node] -= state.p_mw[i]
                    q[node] -= state.q_mvar[i]
                bus[:, PD], bus[:, QD] = p, q
                solved, ok = runpf(dict(
                    version="2", baseMVA=network.base_mva, bus=bus.copy(), gen=gen.copy(), branch=branch.copy(),
                ), option)
                if not ok:
                    raise ValueError(f"Newton failed at second {samples}")
                obs = radial_point_observation(network, tuple(p), tuple(q), branch_powers=True)
                flow = solved["branch"]
                voltage = solved["bus"][:, VM]
                balance = -(p + 1j * q) + 1j * bus[:, BS] * voltage**2
                balance[network.slack] += solved["gen"][0, PG] + 1j * solved["gen"][0, QG]
                for edge, values in zip(network.branches, flow, strict=True):
                    balance[edge.parent] -= values[PF] + 1j * values[QF]
                    balance[edge.child] -= values[PT] + 1j * values[QT]
                errors = {
                    "nodal_p_mw": np.max(abs(balance.real)),
                    "nodal_q_mvar": np.max(abs(balance.imag)),
                    "pcc_p_mw": abs(solved["gen"][0, PG] - obs.pcc_p_mw),
                    "pcc_q_mvar": abs(solved["gen"][0, QG] - obs.pcc_q_mvar),
                    "voltage_pu": np.max(abs(voltage - obs.voltage_pu)),
                    "branch_p_mw": max(np.max(abs(flow[:, PF] - obs.sending_p_mw)), np.max(abs(flow[:, PT] + obs.receiving_p_mw))),
                    "branch_q_mvar": max(np.max(abs(flow[:, QF] - obs.sending_q_mvar)), np.max(abs(flow[:, QT] + obs.receiving_q_mvar))),
                }
                for key, error in errors.items():
                    if not np.isfinite(error) or error > 1e-7:
                        raise ValueError(f"independent mismatch at second {samples}: {key} {error}")
                    maxima[key] = max(maxima.get(key, 0.0), float(error))
                losses += float(np.sum(flow[:, PF] + flow[:, PT])) / 3600
                purchase += max(float(solved["gen"][0, PG]), 0.0) / 3600
                samples += 1
    if samples != len(domain.forecasts) * 60 or bounds.capacity_unproven_intervals or bounds.voltage_unproven_intervals:
        raise ValueError("incomplete study or missing continuous bounds")
    return {
        "scope": "independent_ac_at_each_second_opening_and_archived_continuous_bounds",
        "result_sha256": artifact, "source_sha256": source_digest(),
        "audit_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "solver": "PYPOWER " + version("PYPOWER"), "tolerance_pu": 1e-11,
        "samples": samples, "buses": len(bus), "branches": len(branch),
        "max_absolute_error": maxima, "continuous": asdict(bounds),
        "opening_sample_loss_mwh": losses, "opening_sample_purchase_mwh": purchase,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = audit(args.archive)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(report, stream, allow_nan=False, indent=2)
