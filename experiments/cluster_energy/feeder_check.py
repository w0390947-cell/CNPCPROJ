"""Necessary power and series-loss conditions at Xinzhai L03, never a sufficient test."""

import json
import numpy as np
from .seasons import WEATHER, profile, folder
from .baseline import HERE, save
from .bounds import checked
from .schedule import split


def lower(op, group, data, index, endpoint=False, seconds=None):
    # At a sampled time, allow all batteries to discharge at once. Only under
    # the paired zero-power endpoint condition is the final ramp restriction used.
    step = op.sampling.step_seconds
    net = op.network
    real = data["load"][index].copy()
    for i in group.renewables:
        real[:, op.coordinates[i]] -= data["available"][index, i]
    for i in group.batteries:
        b = op.rows[i]
        power = b.power_mw
        if endpoint:
            t = index * step if seconds is None else seconds
            power = np.minimum(
                power, op.devices[i].ramp_p_mw * np.minimum(t, 86400 - t) / 60
            )
        real[:, op.coordinates[i]] -= power
    # P_sending = P_receiving + R |S_receiving|^2 / (U_child^2 base).
    # Replace |S| by the positive part of a lower bound on P. For any
    # negative lower bound we can still assert nonnegative active losses.
    for b in reversed(net.branches):
        if b.child not in group.buses:
            continue
        p = real[:, b.child]
        if b.r_pu < 0:
            raise ValueError("active source on branch")
        loss = b.r_pu * p.clip(min=0) ** 2 / (net.base_mva * net.voltage_max_pu**2)
        real[:, b.parent] += p + loss
    return real[:, net.slack] - 1e-7


def check(day, step):
    op, _, identity = profile("xinzhai", day, step)
    group = next(g for g in split(op) if identity.branch_ids[g.root] == "L03")
    out = folder(day, step)
    row = json.loads((out / "xinzhai-ref.json").read_bytes())
    data = checked(out, row)
    if np.max(abs(data["load"][:, op.network.slack])) > 1e-12:
        raise ValueError("nonzero slack")
    rating = op.network.branches[group.root].rating_mva
    result = {}
    for endpoint in [False, True]:
        x = lower(op, group, data, np.arange(len(data["pq"])), endpoint)
        bad = np.flatnonzero(x > rating)
        result["zero_power_endpoints" if endpoint else "free_power"] = dict(
            opening_mw=x[0],
            last_sample_mw=x[-1],
            peak_lower_mw=x.max(),
            rating_mva=rating,
            first_violation_second=int(bad[0] * step) if len(bad) else None,
            count=len(bad),
        )
    return result


if __name__ == "__main__":
    rows = {day: check(day, 10) for day in WEATHER if day.endswith("15")}
    save(HERE / "feeder-check.json", rows)
    print(rows)
