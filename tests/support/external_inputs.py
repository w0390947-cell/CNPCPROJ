"""Explicit per-second disturbances shared by workflow and port tests."""

from oilfield_energy.modules.studies.contracts import (
    ExternalCycle,
    ExternalSample,
    SecondInputPolicy,
)


def cluster_external(d, obs, minute=0, load_factor=1.0):
    return tuple(
        ExternalCycle(
            start_second=minute * 60,
            bus_ids=r.network.buses,
            resource_ids=tuple(x.resource_id for x in r.devices.resources),
            policy=SecondInputPolicy(),
            source="captured_profile_with_native_variation",
            source_sha256="test",
            samples=tuple(
                ExternalSample(
                    load_p_mw=tuple(
                        v.low * (load_factor if k >= 20 else 1) for v in o.load_p_mw
                    ),
                    load_q_mvar=tuple(v.low for v in o.load_q_mvar),
                    available_mw=o.available_mw,
                )
                for k in range(61)
            ),
        )
        for r, o in zip(d.regions, obs, strict=True)
    )
