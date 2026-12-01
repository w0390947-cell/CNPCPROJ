"""Read historical terminal targets and validate the current event input."""

from uuid import NAMESPACE_URL, uuid5

from .contracts_energy_events import StorageEnergyEvent
from .contracts_fleet import SingleFleetProfile
from .contracts_inventory import NetworkResearchCase


def profile_energy_events(
    profile: SingleFleetProfile, region: str, events: tuple[StorageEnergyEvent, ...] | None,
) -> tuple[StorageEnergyEvent, ...]:
    if events is None:
        return tuple(
            StorageEnergyEvent(
                event_id=uuid5(NAMESPACE_URL, f"storage-energy/{region}/{device.id}").hex,
                event_type="storage_energy_target",
                target=region, device_id=device.id, deadline_minute=profile.periods * profile.step_minutes,
                target_mwh=device.terminal_mwh, tolerance_mwh=profile.terminal_energy_tolerance_mwh,
            )
            for device in profile.storage if device.terminal_mwh is not None
        )
    devices = {device.id: device for device in profile.storage}
    selected = tuple(event for event in events if event.target == region)
    for event in selected:
        device = devices.get(event.device_id)
        if device is None:
            raise ValueError(f"储能电量事件引用了不存在的储能设备 {event.device_id}")
        if event.deadline_minute > profile.periods * profile.step_minutes:
            raise ValueError(f"储能 {device.id} 的电量目标时刻超出算例时域")
        if not device.minimum_mwh <= event.target_mwh <= device.capacity_mwh:
            raise ValueError(f"储能 {device.id} 的目标电量须在设备的物理电量范围内")
    return selected


def editor_energy_events(case: NetworkResearchCase) -> NetworkResearchCase:
    """Normalize an editable copy. Never rewrite a frozen version on read."""
    profiles = case.region_profiles or (
        {case.network.members[0]: case.fleet_profile} if case.fleet_profile is not None else {}
    )
    if not profiles:
        return case
    events = tuple(
        event for region, profile in profiles.items()
        for event in profile_energy_events(profile, region, case.storage_energy_events)
    )
    cleaned = {
        region: profile.model_copy(update={
            "storage": tuple(device.model_copy(update={"terminal_mwh": None}) for device in profile.storage),
            "terminal_energy_tolerance_mwh": 1e-6,
        })
        for region, profile in profiles.items()
    }
    return case.model_copy(update={
        "storage_energy_events": events,
        "fleet_profile": cleaned.get(case.network.members[0]) if case.fleet_profile is not None else None,
        "region_profiles": cleaned if case.region_profiles else {},
    })
