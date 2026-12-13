"""Screen point feedback variants. Never promote a screen to an execution certificate."""

import argparse
import json
import os
from concurrent.futures import ProcessPoolExecutor
from time import perf_counter

import numpy as np

from .ac import dispatch
from .baseline import OUT, HERE, catalog, save, setup
from .bounds import checked
from .schedule import plan, split
from .reserve import knots
from . import dynamic, feedback


def score(pq, limit, pf):
    p, q = pq.real, pq.imag
    ratio = np.abs(p) / np.maximum(1e-12, abs(pq))
    return dict(
        peak=float(p.max()),
        reverse=int((p < -1e-8).sum()),
        over=int((p > limit + 1e-8).sum()),
        pf_min=float(ratio.min()),
        pf_fail=int(((ratio < pf - 1e-8) & (abs(pq) > 1e-8)).sum()),
        energy_pf=float(
            p.clip(min=0).sum() / np.hypot(p.clip(min=0).sum(), abs(q).sum())
        ),
    )


def terminal_series(op, identity, sending, receiving, lines=None):
    """Positive means incoming at the registered station, not at a chosen root."""
    for line in op.study.daily_power_factor_lines if lines is None else lines:
        if line.flow_branch_id not in identity.branch_ids:
            yield line.branch_id, None
            continue
        k = identity.branch_ids.index(line.flow_branch_id)
        b = op.network.branches[k]
        if line.station_bus == op.network.buses[b.child]:
            pq = receiving[k]
        elif line.station_bus == op.network.buses[b.parent]:
            pq = -sending[k]
        else:
            raise ValueError("unresolved terminal")
        yield (
            line.branch_id,
            pq * (line.parallel_meter.power_fraction if line.parallel_meter else 1.0),
        )


def terminal_bill(values, dt):
    if not values:
        return {"state": "open"}
    pq = np.concatenate(values)
    pos = pq.real.clip(min=0).sum() * dt
    neg = (-pq.real).clip(min=0).sum() * dt
    q = abs(pq.imag).sum() * dt
    scale = np.hypot(pos, q)
    return dict(
        in_mwh=pos,
        out_mwh=neg,
        q_abs_mvarh=q,
        minimum_mw=pq.real.min(),
        export_samples=int((pq.real < -1e-8).sum()),
        pf=float(pos / scale) if scale > 1e-8 else (0 if neg > 1e-8 else None),
    )


def run(args, custom=None, *, bill_ratio=None):
    row, seed, mode, start, stop, stride, reserve, iterations = args
    name = row["name"]
    out = OUT / f"{seed}-1440" if custom is None else custom[0]
    op, _, identity = setup(name, seed) if custom is None else custom[1]
    data = checked(out, row)
    sample_step = row["sampling"].get("step_seconds", 1)
    if sample_step != op.sampling.step_seconds or stride % sample_step:
        raise ValueError("trial and input clocks differ")
    if sample_step != 1 and mode != "nativecap":
        raise ValueError("coarse native trials only support local caps")
    history = json.loads((out / (name + ".json")).read_bytes())
    net = op.network
    begin = perf_counter()
    groups = split(op)
    first = 6 if mode == "early" else 15
    if (
        mode in ("early", "nativecap")
        and len(groups) == 1
        and op.study.min_power_factor >= 0.95
    ):
        reserve = max(reserve, 0.045)
    end = {}
    for group in groups:
        if mode in ("knots", "nativecap", "dynamic", "feedback", "protected", "early"):
            end.update(knots(op, group, reserve, bill_ratio=bill_ratio))
        elif mode != "idle":
            end.update(plan(op, group, int(mode[1:]), reserve, economic=mode[0] == "e"))
    period = np.arange(start * 60, stop * 60, stride)
    positions = period / 60
    storage = {i: np.interp(positions, np.arange(len(e)), e) for i, e in end.items()}
    for bat in op.study.storage:
        if abs(row["terminal"][bat.id] - bat.initial_mwh) > 1e-7:
            raise ValueError("trial requires equal initial and final inventory")
    for i in op.storage:
        p = storage.get(i, np.zeros(len(period)))
        bat = op.rows[i]
        soc = bat.initial_mwh + np.cumsum(
            (np.maximum(-p, 0) * bat.eta_charge - np.maximum(p, 0) / bat.eta_discharge)
            * stride
            / 3600
        )
        if (
            start == 0
            and stop == 1440
            and (
                abs(soc[-1] - bat.initial_mwh) > 1e-6
                or soc.min() < bat.minimum_mwh - 1e-6
                or soc.max() > bat.capacity_mwh + 1e-6
            )
        ):
            raise ValueError("sampled SOC mismatch")
    ratings = np.array([b.rating_mva for b in net.branches])[:, None]
    pqs = []
    mins = []
    maxs = []
    peaks = []
    roots = []
    generation = []
    fleet_q = []
    fleet_p = []
    bad_device = 0
    meters = {line.branch_id: [] for line in op.study.daily_power_factor_lines}
    voltage_sq = 0.0
    above = 0
    if mode in ("nativecap", "dynamic", "feedback", "protected", "early"):
        trajectory, commands = dynamic.build(op, groups, end, reserve, iterations)
        caps = (
            dynamic.local_caps(op, groups, trajectory, reserve)
            if mode == "nativecap"
            else None
        )
        suffix = "" if bill_ratio is None else f"-budget-{bill_ratio}"
        if caps is not None:
            np.savez(
                out / f"{name}-localcaps-{reserve}-{iterations}{suffix}.npz",
                pv_limits=caps,
            )
        np.savez(
            out / f"{name}-response-{reserve}-{iterations}{suffix}.npz",
            trajectory=trajectory,
            commands=commands,
        )
        if mode in ("feedback", "protected", "early"):
            path, issued = feedback.revise(
                op, trajectory, data, groups, reserve, mode != "feedback", first
            )
            np.savez(
                out / f"{name}-{mode}-revision-{reserve}-{iterations}.npz",
                ticks=feedback.clock(first),
                path=path,
                issued=issued,
            )
        for i in op.storage:
            storage[i] = np.interp(positions, np.arange(1441), trajectory[:, 0, i])
    for j in range(0, len(period), 3600):
        ix = period[j : j + 3600]
        if mode in ("nativecap", "dynamic", "feedback", "protected", "early"):
            if mode in ("feedback", "protected", "early"):
                states, p, q = feedback.sample(op, data, ix, trajectory, path, first)
            else:
                states, p, q = dynamic.sample(op, data, ix, trajectory, groups, caps)
            renew = list(op.wind) + list(op.pv)
            above += int(
                (p[renew].T > data["available"][ix // sample_step][:, renew] + 1e-8)
                .any(1)
                .sum()
            )
        else:
            states, p, q = dispatch(
                op,
                groups,
                data["load"][ix],
                data["q"][ix],
                data["available"][ix],
                {i: v[j : j + 3600] for i, v in storage.items()},
                reserve,
                iterations,
                mode == "knots",
            )
        pq, v, send, recv = states
        for key, values in terminal_series(op, identity, send, recv):
            if values is not None:
                meters[key].append(values)
        voltage_sq += float(abs(np.delete(v, net.slack, axis=0) ** 2 - 1).sum())
        limits = np.array([r.s_mva for r in op.devices])[:, None]
        bad_device += int((np.hypot(p, q) > limits + 1e-8).any(0).sum())
        pqs.append(pq)
        mins.append(v.min(0))
        maxs.append(v.max(0))
        peaks.append((np.maximum(abs(send), abs(recv)) / ratings).max(0))
        roots.append(recv[[f.root for f in groups]])
        generation.append(p[list(op.wind) + list(op.pv)].sum(0))
        fleet_p.append(p[:, ix % 60 == 0])
        fleet_q.append(q[:, ix % 60 == 0])
    pq = np.concatenate(pqs)
    p = np.concatenate(fleet_p, axis=1)
    q = np.concatenate(fleet_q, axis=1)
    minute_ramp = np.array([r.ramp_p_mw for r in op.devices])[:, None]
    lo, hi, loading = map(np.concatenate, (mins, maxs, peaks))
    dt = stride / 3600
    received = np.concatenate(roots, axis=1)
    purchased = pq.real.clip(min=0)
    original = data["pq"][period // sample_step, 0].clip(min=0)
    tariff = np.array(op.study.purchase_price)[period // 900]
    throughput = sum(abs(v).sum() * dt for v in storage.values())
    checks = score(pq, net.pcc_max_mw, op.study.min_power_factor)
    checks["above_availability"] = above
    checks["stations"] = {k: terminal_bill(v, dt) for k, v in meters.items()}
    checks["mean_deviation_sq"] = voltage_sq / (len(period) * (len(net.buses) - 1))
    checks.update(
        voltage_low=float(lo.min()),
        voltage_high=float(hi.max()),
        voltage_fail=int(
            ((lo < net.voltage_min_pu - 1e-8) | (hi > net.voltage_max_pu + 1e-8)).sum()
        ),
        loading_max=float(loading.max()),
        thermal_fail=int((loading > 1 + 1e-8).sum()),
        feeder_reverse=int((received.real < -1e-8).any(0).sum()),
        device_s_fail=bad_device,
        ramp_p_minutes=int((abs(np.diff(p, axis=1)) > minute_ramp + 1e-7).any(0).sum()),
        ramp_q_minutes=int(
            (
                abs(np.diff(q, axis=1)).sum(0) > op.model.aggregate_q_ramp_mvar + 1e-7
            ).sum()
        ),
        roots={
            identity.branch_ids[g.root]: score(received[k], 1e10, 0.9)
            for k, g in enumerate(groups)
        },
    )
    if abs(original.sum() * dt - row["purchased_mwh"]) > 1e-7 and (
        start,
        stop,
        stride,
    ) == (0, 1440, sample_step):
        raise ArithmeticError("partial metering")
    report = dict(
        name=name,
        seconds=perf_counter() - begin,
        original_mwh=original.sum() * dt,
        candidate_mwh=purchased.sum() * dt,
        original_cost=original @ tariff * dt
        + sum(s["throughput_cost_cny"] for s in history[start:stop]),
        candidate_cost=purchased @ tariff * dt
        + throughput * op.study.storage_throughput_cny_per_mwh,
        throughput_mwh=throughput,
        renewables_mwh=np.concatenate(generation).sum() * dt,
        losses_mwh=(
            pq.real.sum()
            - data["load"][period // sample_step].sum()
            + np.concatenate(generation).sum()
            + sum(v.sum() for v in storage.values())
        )
        * dt,
        checks=checks,
    )
    return report, pq


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        default="e15",
        choices=(
            "idle",
            "e15",
            "e30",
            "e60",
            "c15",
            "e5",
            "knots",
            "nativecap",
            "dynamic",
            "feedback",
            "protected",
            "early",
        ),
    )
    parser.add_argument("--seed", type=int, default=20261110)
    parser.add_argument("--stride", type=int, default=60, choices=(1, 5, 15, 30, 60))
    parser.add_argument("--reserve", type=float, default=0.01)
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--stop", type=int, default=1440)
    a = parser.parse_args()
    if not 0 <= a.start < a.stop <= 1440 or a.reserve < 0 or a.iterations < 0:
        parser.error("illegal period or reserve")
    now = perf_counter()
    baseline = json.loads((OUT / f"{a.seed}-1440/baseline.json").read_bytes())
    limits = catalog().cluster_limits
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        results = list(
            pool.map(
                run,
                [
                    (
                        r,
                        a.seed,
                        a.mode,
                        a.start,
                        a.stop,
                        a.stride,
                        a.reserve,
                        a.iterations,
                    )
                    for r in baseline["regions"]
                ],
            )
        )
    rows = [r for r, _ in results]
    summary = {
        k: sum(r[k] for r in rows)
        for k in ("original_mwh", "candidate_mwh", "original_cost", "candidate_cost")
    }
    summary["reduction_pct"] = 100 * (
        1 - summary["candidate_mwh"] / summary["original_mwh"]
    )
    summary["joint"] = score(
        sum(pq for _, pq in results), limits.import_limit_mw, limits.min_power_factor
    )
    summary["wall_seconds"] = perf_counter() - now
    tag = f"{a.mode}-{a.seed}-{a.start}-{a.stop}-{a.stride}-{a.reserve}-{a.iterations}"
    scope = (
        "device_response_screen_not_certified"
        if a.mode in ("nativecap", "dynamic", "feedback", "protected", "early")
        else "instantaneous_feedback_screen_not_certified"
    )
    if a.mode == "nativecap":
        scope = "native_wind_and_pv_with_minute_storage_and_svg_not_certified"
    save(
        HERE / f"trial-{tag}.json",
        dict(scope=scope, parameters=vars(a), summary=summary, regions=rows),
    )
    print(summary)


if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    main()
