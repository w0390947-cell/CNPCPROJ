"""Regional loss options share their voltage budget before joint certification."""

from oilfield_energy.modules.dispatch.contracts import RegionalLossVoltageOption
from oilfield_energy.modules.dispatch.highs import select_loss_voltage_options


def test_voltage_reducing_region_can_offset_a_loss_reducing_region():
    options = (
        (RegionalLossVoltageOption(1, 3), RegionalLossVoltageOption(0.5, 4)),
        (RegionalLossVoltageOption(1, 3), RegionalLossVoltageOption(1.1, 1.5)),
    )
    assert select_loss_voltage_options(options, 5.8, (), ()) == (1, 1)
    assert select_loss_voltage_options(options, 5.8, ((1, 1),), ()) == (0, 1)
    assert select_loss_voltage_options(options, 5.8, (), ((1, 1),)) is None
