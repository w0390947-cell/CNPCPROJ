"""Cross-check paired ledgers and published constraints against local experiment archives."""

import json
from hashlib import sha256

import numpy as np
from tools.measure_yanan_cluster_objectives import yanan_line_meter_points
from .trial import terminal_series, terminal_bill
from . import dynamic
from .baseline import OUT, HERE, PIN, setup, save
from .bounds import checked
from .schedule import split


def close(value, expected, tolerance=1e-6):
    if not np.allclose(value, expected, rtol=0, atol=tolerance):
        raise ArithmeticError((value, expected))


def audit(seed):
    folder = OUT / f"{seed}-1440"
    raw = (folder / "baseline.json").read_bytes()
    base = json.loads(raw)
    ceiling = json.loads((HERE / f"ceiling-{seed}.json").read_bytes())
    if (
        base["cluster_sha256"] != PIN
        or sha256(raw).hexdigest() != ceiling["baseline_sha256"]
    ):
        raise ValueError("wrong baseline or mismatched ceiling")
    trial = json.loads(
        (HERE / f"trial-nativecap-{seed}-0-1440-1-0.025-6.json").read_bytes()
    )
    rows = {}
    for b, r in zip(base["regions"], trial["regions"], strict=True):
        name = b["name"]
        if name != r["name"]:
            raise ValueError("region mismatch")
        data = checked(folder, b)
        op, _, identity = setup(name, seed)
        lines = yanan_line_meter_points(name.upper(), op.study.daily_power_factor_lines)
        metered = {line.branch_id: [] for line in lines}
        ref = json.loads((folder / (name + ".json")).read_bytes())
        gen = sum(m["pv_used_mw"] + m["wind_mw"] for m in ref) / 60
        losses = sum(m["loss_mwh"] for m in ref)
        close(b["purchased_mwh"], r["original_mwh"])
        close(b["cost_cny"], r["original_cost"])
        cap = (
            0.045
            if len(split(op)) == 1 and op.study.min_power_factor >= 0.95
            else 0.025
        )
        states = np.load(folder / f"{name}-response-{cap}-6.npz")["trajectory"]
        limits = np.load(folder / f"{name}-localcaps-{cap}-6.npz")["pv_limits"]
        close(limits, dynamic.local_caps(op, split(op), states, cap))
        through = 0.0
        energy = 0.0
        stocks = {}
        for i in op.storage:
            unit = op.rows[i]
            p = states[:, 0, i]
            close(p[[0, -1]], 0.0)
            if (p[1:] * p[:-1] < -1e-10).any():
                raise ArithmeticError("sign change within minute")
            flow = (p[1:] + p[:-1]) / 120
            e = unit.initial_mwh + np.cumsum(
                (-flow).clip(min=0) * unit.eta_charge
                - flow.clip(min=0) / unit.eta_discharge
            )
            close(e[-1], b["terminal"][unit.id])
            if e.min() < unit.minimum_mwh - 1e-7 or e.max() > unit.capacity_mwh + 1e-7:
                raise ArithmeticError("storage bounds")
            energy += flow.sum()
            through += abs(flow).sum()
            stocks[unit.id] = dict(minimum=e.min(), maximum=e.max(), terminal=e[-1])
        close(through, r["throughput_mwh"])
        demand = data["load"].sum() / 3600
        close(
            demand + r["losses_mwh"] - energy - r["renewables_mwh"], r["candidate_mwh"]
        )
        # Independently replay the full day of the retained option from saved limits.
        imported = []
        renew = []
        for k in range(0, 86400, 3600):
            ac, p, _ = dynamic.sample(
                op, data, np.arange(k, k + 3600), states, split(op), limits
            )
            imported.append(ac[0])
            for key, values in terminal_series(op, identity, ac[2], ac[3], lines):
                if values is not None:
                    metered[key].append(values)
            renew.append(p[list(op.wind) + list(op.pv)].sum(0))
        pq = np.concatenate(imported)
        close(np.concatenate(renew).sum() / 3600, r["renewables_mwh"])
        positive = pq.real.clip(min=0)
        close(positive.sum() / 3600, r["candidate_mwh"])
        close(
            positive @ np.repeat(op.study.purchase_price, 900) / 3600
            + through * op.study.storage_throughput_cny_per_mwh,
            r["candidate_cost"],
        )
        bad = np.flatnonzero(
            abs(pq.real) < (op.study.min_power_factor - 1e-8) * abs(pq)
        )
        close(len(bad), r["checks"]["pf_fail"])
        rows[name] = dict(
            stations={
                key: terminal_bill(values, 1 / 3600) for key, values in metered.items()
            },
            generation_gain=r["renewables_mwh"] - gen,
            losses_saved=losses - r["losses_mwh"],
            baseline_net_storage_draw=demand
            + losses
            - gen
            - data["pq"][:, 0].sum() / 3600,
            candidate_net_storage_draw=energy,
            stocks=stocks,
            opening_p_mw=pq.real[0],
            opening_q_mvar=pq.imag[0],
            bad_pf_seconds=bad.tolist(),
            input_sha256=b["inputs_sha256"],
        )
    if sum(len(r["stations"]) for r in rows.values()) != 18:
        raise ValueError("station scope mismatch")
    totals = {
        k: sum(r[k] for r in rows.values())
        for k in (
            "generation_gain",
            "losses_saved",
            "baseline_net_storage_draw",
            "candidate_net_storage_draw",
        )
    }
    close(
        totals["generation_gain"]
        + totals["losses_saved"]
        + totals["candidate_net_storage_draw"]
        - totals["baseline_net_storage_draw"],
        trial["summary"]["original_mwh"] - trial["summary"]["candidate_mwh"],
    )
    print(seed, totals)
    save(
        HERE / f"audit-{seed}.json",
        dict(seed=seed, source=base["source"], totals=totals, regions=rows),
    )


if __name__ == "__main__":
    for seed in (20261110, 20261111):
        audit(seed)
