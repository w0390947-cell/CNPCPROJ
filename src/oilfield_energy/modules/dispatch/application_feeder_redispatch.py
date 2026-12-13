"""Check the declared end-state tolerances for a feeder redispatch window."""

from oilfield_energy.modules.resources.contracts import DeviceState, MultiDeviceState

_ENDPOINT_TOLERANCE_MW = 1e-8
_ENDPOINT_ENERGY_TOLERANCE_MWH = 1e-9


def matches_feeder_redispatch_reference(
    actual: DeviceState, reference: DeviceState
) -> bool:
    """Compare the boundary with explicit active-power and inventory tolerances."""
    if actual.q_mvar != reference.q_mvar or any(
        abs(a - b) > _ENDPOINT_TOLERANCE_MW
        for a, b in zip(actual.p_mw, reference.p_mw, strict=True)
    ):
        return False
    if isinstance(actual, MultiDeviceState) and isinstance(reference, MultiDeviceState):
        return (
            actual.storage_energy_mwh.keys() == reference.storage_energy_mwh.keys()
            and all(
                abs(actual.storage_energy_mwh[key] - value)
                <= _ENDPOINT_ENERGY_TOLERANCE_MWH
                for key, value in reference.storage_energy_mwh.items()
            )
        )
    return actual.model_copy(update={"p_mw": reference.p_mw}) == reference
