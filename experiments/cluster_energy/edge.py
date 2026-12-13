"""One-second input diagnostics, without changing the current controller's boundary conditions."""

from .baseline import HERE, save
from .seasons import profile
from .feeder_check import lower
from .schedule import split
import numpy as np


def identify(day):
    op, _, identity = profile("xinzhai", day, 1)
    group = next(g for g in split(op) if identity.branch_ids[g.root] == "L03")
    return op, group, op.network.branches[group.root].rating_mva


def inputs(op, minutes):
    samples = [s for minute in minutes for s in op.external(minute).samples[:-1]]
    return dict(
        load=np.array([s.load_p_mw for s in samples]),
        available=np.array([s.available_mw for s in samples]),
    )


def winter():
    op, g, rating = identify("20240115")
    first = 1007
    obs = inputs(op, range(first, 1440))
    load = obs["load"][:, g.buses].sum(1)
    net = load - obs["available"][:, g.renewables].sum(1)
    batteries = [op.rows[i] for i in g.batteries]
    # Explicit scan over the critical block from the 10 s test. Even at full
    # charge entering this interval the required final stock is unavailable for discharge.
    stock = sum((b.capacity_mwh - b.initial_mwh) * b.eta_discharge for b in batteries)
    surplus = sum(b.power_mw for b in batteries) / 3600 + 1e-7
    minimum = net.sum() / 3600 - stock - surplus
    excess = minimum - rating * len(net) / 3600
    x = lower(op, g, obs, np.arange(len(net)))
    return dict(
        first_minute=first,
        stop_minute=1440,
        seconds=len(net),
        rating_mva=rating,
        net_mwh=net.sum() / 3600,
        max_stock_credit_mwh=stock,
        sample_allowance_mwh=surplus,
        minimum_import_mwh=minimum,
        missing_mwh=excess,
        average_required_mw=minimum * 3600 / len(net),
        violating_instants_even_at_max_discharge=int((x > rating).sum()),
    )


def spring():
    op, g, rating = identify("20240415")
    data = inputs(op, [1439])
    actual = lower(op, g, data, np.array([59]), True, np.array([86399]))[0]
    # Hold one declared disturbance near the upper edge for 30 s. Local
    # load factors have positive sign and local wind/PV factors negative.
    # This is not an assertion about the specific seeded realization.
    policy = op.sampling
    common = policy.common_fraction
    amplitude = 0.99
    loads = {s.bus_id: s.values[-1] for s in op.plant.load_p}
    high_load = np.array(
        [[loads[b] * (1 + policy.load_fraction * amplitude) for b in op.network.buses]]
    )
    low_gen = np.array(
        [
            [
                op.availability[r.resource_id][-1]
                * (1 + policy.renewable_fraction * (2 * common - 1) * amplitude)
                if r.resource_id in op.availability
                else 0.0
                for r in op.devices
            ]
        ]
    )
    bound = lower(
        op,
        g,
        dict(load=high_load, available=low_gen),
        np.array([0]),
        True,
        np.array([86399]),
    )[0]
    return dict(
        second=86399,
        rating_mva=rating,
        seeded_lower_mw=actual,
        stress_lower_mw=bound,
        stress_amplitude=amplitude,
        scope="common and load positive, local generation negative, envelope only, zero final battery power",
    )


def autumn():
    op, g, rating = identify("20241015")
    data = inputs(op, [0])
    return dict(
        second=0,
        required_mw=lower(op, g, data, np.array([0]), True)[0],
        rating_mva=rating,
        scope="zero initial battery power only",
    )


if __name__ == "__main__":
    output = dict(winter=winter(), spring=spring(), autumn=autumn())
    save(HERE / "edge.json", output)
    print(output)
