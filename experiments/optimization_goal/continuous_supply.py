"""Offline continuous bounds for piecewise-affine sampled radial supplies."""

from fractions import Fraction as F

from oilfield_energy.kernel.enclosures import lower, upper
from oilfield_energy.modules.power_flow.api import (
    certify_affine_ac_path,
    certify_sampled_ac_window,
    parent_terminal_import_lower_bounds,
    receiving_active_lower_bounds,
)
from oilfield_energy.modules.power_flow.contracts import PowerInterval

from experiments.optimization_goal.audit_cluster_native_pcc import ExchangeBounds


def exact_net(region, observation, state):
    def axis(loads, injections):
        net = list(map(F, loads))
        if len(net) != len(region.network.buses):
            raise ValueError("unmatched demand axis")
        for resource, value in zip(region.devices.resources, injections, strict=True):
            net[region.network.buses.index(resource.bus)] -= F(value)
        return tuple(net)

    return axis(observation.load_p_mw, state.p_mw), axis(observation.load_q_mvar, state.q_mvar)


def ranges(indices):
    """Contiguous half-open spans in elapsed seconds."""
    result = []
    for t in indices:
        if result and result[-1][1] == t:
            result[-1][1] += 1
        else:
            result.append([t, t + 1])
    return result


def low_pf_throughout(p, q, minimum):
    if p.low < 0:
        return False
    least_q = max(F(0), F(q.low), -F(q.high))
    threshold = F(minimum) ** 2
    return least_q**2 * threshold > F(p.high) ** 2 * (1 - threshold)


class SupplyBounds:
    def __init__(self, grid, link=None, *, maximum_bisections=0):
        if type(maximum_bisections) is not int or not 0 <= maximum_bisections <= 5:
            raise ValueError("invalid AC bisection depth")
        self.maximum_bisections = maximum_bisections
        self.refined_seconds = []
        self.grid = grid
        self.link = link
        self.roots = [i for i, branch in enumerate(grid.branches) if branch.parent == grid.slack]
        self.exchange = ExchangeBounds()
        self.seconds = 0
        self.windows = 0
        self.floor = {}
        self.voltage_min = self.loading = self.voltage_max = None
        self.donor_min = self.donor_max = None
        self.low_pf = []
        self.uncertain_pf = []
        self.direction_unproven = []

    def add(self, rows):
        def enclose(row):
            return tuple(PowerInterval(low=lower(x), high=upper(x)) for x in row)

        if len(rows) != 61:
            raise ValueError("one native minute must contain both endpoints")
        ps, qs = zip(*rows, strict=True)
        self._bound(tuple(map(enclose, ps)), tuple(map(enclose, qs)))

    def _bound(self, ps, qs):
        width = len(ps) - 1
        cert = certify_sampled_ac_window(self.grid, ps, qs)
        if width == 1 and self.maximum_bisections and not cert.certified:
            refined = certify_affine_ac_path(
                self.grid, ps[0], qs[0], ps[1], qs[1],
                maximum_bisections=self.maximum_bisections,
            )
            if refined.certified:
                cert = refined
                self.refined_seconds.append(self.seconds)
        p, q = cert.pcc_p_mw, cert.pcc_q_mvar
        pf_alert = cert.reason == "power factor envelope"
        if (not cert.certified and not pf_alert) or p is None or q is None:
            if width == 1:
                raise ValueError(f"unproven AC interval {self.seconds}: {cert.reason}")
            return self._split(ps, qs)
        # The nodal hull includes all the affine subpaths. Split if its lost
        # temporal correlation prevents a proof at a monitored receiving end.
        hull = tuple(PowerInterval(low=min(x.low for x in axis), high=max(x.high for x in axis))
                     for axis in zip(*ps, strict=True))
        a, b = (ps[0], ps[1]) if width == 1 else (hull, hull)
        receiving = receiving_active_lower_bounds(self.grid, a, b, cert.branch_current_pu_bounds)
        watched = self.roots + ([] if self.link is None else [self.link])
        uncertain = any(receiving[i] < 0 for i in watched)
        if width > 1 and (uncertain or pf_alert):
            return self._split(ps, qs)
        if uncertain:
            self.direction_unproven.append(self.seconds)
        if pf_alert:
            target = self.low_pf if low_pf_throughout(p, q, self.grid.pf_min) else self.uncertain_pf
            target.append(self.seconds)
        for i in watched:
            self.floor[i] = min(self.floor.get(i, receiving[i]), receiving[i])
        if self.link is not None:
            donor = parent_terminal_import_lower_bounds(
                self.grid, a, b, cert.branch_current_pu_bounds
            )[self.link]
            # Positive series losses make donor import <= -receiver import.
            ceiling = -receiving[self.link]
            self.donor_min = donor if self.donor_min is None else min(donor, self.donor_min)
            self.donor_max = ceiling if self.donor_max is None else max(ceiling, self.donor_max)
        lo = min(v.low for v in cert.voltage_bounds)
        hi = max(v.high for v in cert.voltage_bounds)
        load = max(upper(F(s) / F(line.rating_mva)) for s, line in
                   zip(cert.branch_mva_upper, self.grid.branches, strict=True))
        self.voltage_min = lo if self.voltage_min is None else min(lo, self.voltage_min)
        self.voltage_max = hi if self.voltage_max is None else max(hi, self.voltage_max)
        self.loading = load if self.loading is None else max(load, self.loading)
        for _ in range(width):
            self.exchange.add(F(p.low), F(q.low), F(q.high))
        self.seconds += width
        self.windows += 1

    def _split(self, ps, qs):
        mid = (len(ps) - 1) // 2
        self._bound(ps[:mid+1], qs[:mid+1])
        self._bound(ps[mid:], qs[mid:])

    def report(self):
        return dict(
            network=self.grid.network_id, seconds=self.seconds, certified_windows=self.windows,
            voltage_pu=(self.voltage_min, self.voltage_max), loading_upper=self.loading,
            exchange=self.exchange.report(), roots=self.roots, link=self.link,
            receiving_floor_mw=self.floor, donor_import_mw=(self.donor_min, self.donor_max),
            direction_unproven=ranges(self.direction_unproven),
            pf_enforced=self.grid.enforce_power_factor, threshold=self.grid.pf_min,
            low_pf_intervals=ranges(self.low_pf), uncertain_pf_intervals=ranges(self.uncertain_pf),
        )
