"""Independent analytic checks of the shared patent-two execution semantics."""

from itertools import product

import pytest

from oilfield_energy.kernel.intervals import Interval as I
from oilfield_energy.modules.control.api import (
    certify_device_transition,
    certify_cluster_device_transition,
    execute_tube_command,
    execute_cluster_device_command,
    certify_energy_return,
    energy_return_command,
    point_box,
    tube_contains,
)
from oilfield_energy.modules.control.contracts import (
    EnergyReturnPolicy,
    TubeCommand,
    TubeState,
)
from tests.unit.control.test_device_tube import model


def delta(a, b, eta_ch=0.9, eta_dis=0.8, minutes=1):
    # Independent triangle areas at the zero crossing.
    if a * b >= 0:
        mean = (a + b) / 2
        return (-mean / eta_dis if mean >= 0 else -mean * eta_ch) * minutes / 60
    cross = abs(a) / (abs(a) + abs(b))
    first, second = a * cross / 2, b * (1 - cross) / 2
    return (
        sum(-p / eta_dis if p >= 0 else -p * eta_ch for p in (first, second))
        * minutes
        / 60
    )


def battery_model(alpha=0.4):
    m = model()
    return m.model_copy(
        update={
            "resources": (
                m.resources[0],
                m.resources[1].model_copy(update={"alpha_p": alpha}),
            )
        }
    )


@pytest.mark.parametrize("alpha", (1, 0.4, 0.05))
@pytest.mark.parametrize(
    "start,command", ((0, 0.6), (0.6, 0), (0.3, -0.5), (-0.3, 0.5), (-0.2, -0.2))
)
def test_single_and_cluster_share_response_integral_and_every_partial_energy(
    alpha, start, command
):
    m = battery_model(alpha)
    s = TubeState(p_mw=(1, start), q_mvar=(0, 0), energy_mwh=1)
    u = TubeCommand(p_mw=(1, command), q_mvar=(0, 0))
    proof = certify_device_transition(m, point_box(s), u)
    assert certify_cluster_device_transition(m, point_box(s), u) == proof
    actual = execute_tube_command(m, s, u)
    assert execute_cluster_device_command(m, s, u) == actual
    end = start + alpha * (command - start)
    assert actual.p_mw[1] == pytest.approx(end)
    assert actual.energy_mwh == pytest.approx(1 + delta(start, end), abs=2e-15)
    for j in range(101):
        fraction = j / 100
        p = start + fraction * (end - start)
        assert proof.path.energy_mwh.contains(1 + delta(start, p, minutes=fraction))


def test_reversal_extremum_is_checked_even_when_both_boundary_energies_are_legal():
    m = battery_model(1)
    s = TubeState(p_mw=(1, 0.3), q_mvar=(0, 0), energy_mwh=0.2005)
    u = TubeCommand(p_mw=(1, -0.3), q_mvar=(0, 0))
    assert 0.2 < s.energy_mwh + delta(0.3, -0.3) < 2
    with pytest.raises(ValueError, match="energy envelope"):
        certify_device_transition(m, point_box(s), u)


def test_energy_feedback_encloses_lagged_state_energy_and_zero_crossings():
    m = battery_model(0.4)
    s = TubeState(p_mw=(1, 0), q_mvar=(0, 0), energy_mwh=1)
    box = point_box(s).model_copy(
        update={
            "p_mw": (I(low=1, high=1), I(low=-0.1, high=0.1)),
            "energy_mwh": I(low=0.998, high=1.002),
        }
    )
    policy = EnergyReturnPolicy(
        base=TubeCommand(p_mw=(1, 0), q_mvar=(0, 0)),
        target_mwh=1,
        charge_limit_mw=0.4,
        discharge_limit_mw=0.4,
    )
    proof = certify_energy_return(m, box, policy)
    for p, e in product((-0.1, -0.05, 0, 0.05, 0.1), (0.998, 0.999, 1, 1.001, 1.002)):
        state = s.model_copy(update={"p_mw": (1, p), "energy_mwh": e})
        actual = execute_tube_command(m, state, energy_return_command(m, state, policy))
        assert tube_contains(proof.endpoint, actual)


def test_braking_consumes_energy_and_rejects_legacy_device_identity():
    m = battery_model(0.4)
    s = TubeState(p_mw=(1, 0.1), q_mvar=(0, 0), energy_mwh=1)
    policy = EnergyReturnPolicy(
        base=TubeCommand(p_mw=(1, 0), q_mvar=(0, 0)),
        target_mwh=1,
        charge_limit_mw=0.4,
        discharge_limit_mw=0.4,
        brake=True,
    )
    u = energy_return_command(m, s, policy)
    actual = execute_tube_command(m, s, u)
    assert actual.p_mw[1] == 0
    assert actual.energy_mwh == pytest.approx(1 - 0.1 / 120 / 0.8)
    with pytest.raises(ValueError, match="model"):
        certify_device_transition(
            m.model_copy(update={"version": "unified-device-v1"}), point_box(s), u
        )
