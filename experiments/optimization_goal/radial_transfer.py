"""Build an offline radial supply variant without merging independent voltage sources."""

from dataclasses import dataclass
from math import isfinite

from oilfield_energy.modules.power_flow.contracts import RadialEnvelope

Axis = tuple[int, int]


@dataclass(frozen=True)
class SupplyComponent:
    grid: RadialEnvelope
    axes: tuple[Axis, ...]
    link: int | None


@dataclass(frozen=True)
class RadialTransfer:
    components: tuple[SupplyComponent, ...]
    isolated: tuple[Axis, ...]

    def map_values(self, original: tuple[tuple[float, ...], ...]) -> tuple[tuple[float, ...], ...]:
        if any(original[region][index] != 0 for region, index in self.isolated):
            raise ValueError("a removed terminal has nonzero injection")
        return tuple(tuple(original[r][i] for r, i in component.axes) for component in self.components)


def transfer(
    donor: RadialEnvelope, receiver: RadialEnvelope, open_end: str, subtree_root: str, scale: float,
) -> RadialTransfer:
    """Replace a dead-end stub by a single feeder to a detached same-voltage subtree."""
    if not isfinite(scale) or scale <= 0 or donor.base_mva != receiver.base_mva:
        raise ValueError("transfer requires a positive impedance and common power base")
    if (donor.voltage_min_pu, donor.voltage_max_pu) != (receiver.voltage_min_pu, receiver.voltage_max_pu):
        raise ValueError("different voltage limits require explicit nodal limits")
    end, root = donor.buses.index(open_end), receiver.buses.index(subtree_root)
    if end == donor.slack or root == receiver.slack or any(b.parent == end for b in donor.branches):
        raise ValueError("only a leaf terminal can serve a non-source subtree")
    stub = next(b for b in donor.branches if b.child == end)
    old = next(b for b in receiver.branches if b.child == root)
    if stub.tap != 1 or old.tap != 1 or old.parent != receiver.slack:
        raise ValueError("expected an equal-voltage incoming feeder at the receiving root")
    moved = {root}
    for b in receiver.branches:
        if b.parent in moved:
            moved.add(b.child)
    source = (donor, receiver)
    primary = [(0, i) for i in range(len(donor.buses)) if i != end]
    primary.extend((1, i) for i in sorted(moved))
    remaining = [(1, i) for i in range(len(receiver.buses)) if i not in moved]
    isolated = [(0, end)]

    def build(axes: list[Axis], supply: int) -> SupplyComponent:
        grid = source[supply]
        ids = {key: i for i, key in enumerate(axes)}
        branches = []
        link = None
        for r, network in enumerate(source):
            for b in network.branches:
                if (r, b.child) not in ids:
                    continue
                if (r, b.child) == (1, root):
                    link = len(branches)
                    branches.append(stub.model_copy(update={
                        "parent": ids[0, stub.parent], "child": ids[1, root],
                        "r_pu": stub.r_pu * scale, "x_pu": stub.x_pu * scale,
                    }))
                else:
                    branches.append(b.model_copy(update={"parent": ids[r, b.parent], "child": ids[r, b.child]}))
        data = grid.model_dump()
        data.update(
            network_id=f"offline/{grid.network_id}/{open_end}/{subtree_root}/{scale}",
            buses=tuple(f"{r}/{source[r].buses[i]}" for r, i in axes),
            shunt_q_mvar=tuple(source[r].shunt_q_mvar[i] for r, i in axes),
            branches=tuple(branches), slack=ids[supply, grid.slack],
        )
        return SupplyComponent(RadialEnvelope.model_validate(data), tuple(axes), link)

    components = [build(primary, 0)]
    if len(remaining) == 1:
        isolated.extend(remaining)
    else:
        components.append(build(remaining, 1))
    if any(source[r].shunt_q_mvar[i] for r, i in isolated):
        raise ValueError("a removed terminal has a shunt")
    return RadialTransfer(tuple(components), tuple(isolated))
