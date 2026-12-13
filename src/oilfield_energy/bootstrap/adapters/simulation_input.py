"""Resolve the frozen input version before entering the shared job workflow."""

from hashlib import sha256
from typing import Iterable, cast

from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile
from oilfield_energy.workflows.research_case.contracts_cluster_fleet import FrozenClusterFleetRun
from oilfield_energy.workflows.research_case.contracts_hour import (
    FrozenFleetRun,
    HourStudyInput,
)
from oilfield_energy.workflows.research_case.contracts_inventory import execution_region_id
from oilfield_energy.workflows.simulation.prepared_fleet import SimulationInput

from .cluster_fleet_inputs import ClusterFleetProfile
from .recipe_fleet import compile_recipe_profiles, uses_recipe_fleet
from .research_case import load_frozen_input, read_frozen_recipe
from .research_catalog import freeze_network
from .research_hour import verify_hour_inventory
from .runtime_versions import research_runtime
from .single_fleet_input import FleetProfile, fleet_from_hour, verify_fleet_profile
from .source_snapshot import source_digest


def load_simulation_input(envelope: dict[str, object]) -> SimulationInput:
    if envelope.get("research_version") == 4:
        frozen = FrozenClusterFleetRun.model_validate(envelope)
        if (
            freeze_network(frozen.case)[0] != frozen.revision
            or frozen.code_sha256 != source_digest()
            or frozen.runtime_versions != research_runtime()
        ):
            raise ValueError("frozen cluster input, code or runtime identity changed before execution")
        member_profiles: list[tuple[str, FleetProfile]] = []
        for region in frozen.case.network.regions:
            if frozen.case.region_profiles:
                study = frozen.case.region_profiles[region.id]
                verify_fleet_profile(study, region)
                events = tuple(e for e in frozen.case.execution_events if e.target == region.id)
                member_profiles.append((execution_region_id(region.id), FleetProfile(
                    study, region, frozen.revision, execution_events=events,
                    storage_energy_events=profile_energy_events(study, region.id, frozen.case.storage_energy_events),
                    device_command_events=tuple(e for e in frozen.case.device_command_events if e.target == region.id),
                )))
        for member, pin in zip(frozen.member_inputs, frozen.case.member_cases, strict=True):
            if freeze_network(member)[0] != pin.input_sha256 or member.fleet_profile is None:
                raise ValueError("frozen study has a different member input")
            region, study = member.network.regions[0], member.fleet_profile
            verify_fleet_profile(study, region)
            events = tuple(e for e in frozen.case.execution_events if e.target == region.id)
            member_profiles.append((execution_region_id(region.id), FleetProfile(
                study, region, pin.input_sha256, execution_events=events,
                storage_energy_events=profile_energy_events(
                    study, region.id, frozen.case.storage_energy_events
                    if frozen.case.storage_energy_events is not None else member.storage_energy_events,
                ),
                device_command_events=tuple(e for e in frozen.case.device_command_events if e.target == region.id),
            )))
        assert frozen.case.cluster_limits is not None
        return ClusterFleetProfile(
            profiles=tuple(member_profiles),
            import_limit_mw=frozen.case.cluster_limits.import_limit_mw,
            min_power_factor=frozen.case.cluster_limits.min_power_factor,
            startup_generation_fraction=frozen.case.cluster_limits.startup_generation_fraction,
            revision=frozen.revision,
            tie_names=tuple(tie.name for tie in frozen.case.network.ties),
            backup_mode=frozen.case.cluster_limits.backup_mode,
            network_objective=frozen.case.cluster_limits.network_objective,
        )
    if envelope.get("research_version") == 3:
        frozen = FrozenFleetRun.model_validate(envelope)
        raw = frozen.profile_json.encode("utf-8")
        if (
            sha256(raw).hexdigest() != frozen.profile_sha256
            or freeze_network(frozen.case)[0] != frozen.revision
            or frozen.code_sha256 != source_digest()
            or frozen.runtime_versions != research_runtime()
        ):
            raise ValueError(
                "frozen fleet input, code or runtime identity changed before execution"
            )
        if frozen.case.fleet_profile is not None:
            profile = SingleFleetProfile.model_validate_json(raw)
            if profile != frozen.case.fleet_profile:
                raise ValueError("frozen profile differs from the saved case")
            verify_fleet_profile(profile, frozen.case.network.regions[0])
        else:
            old = HourStudyInput.model_validate_json(raw)
            if (old.source_case_id, old.source_input_sha256) != (
                frozen.case_id,
                frozen.revision,
            ):
                raise ValueError(
                    "frozen profile belongs to a different inventory revision"
                )
            verify_hour_inventory(old, frozen.case)
            profile = fleet_from_hour(old)
        return FleetProfile(
            profile, frozen.case.network.regions[0], frozen.profile_sha256, frozen.pcc_target,
            frozen.case.execution_events,
            profile_energy_events(profile, frozen.case.network.members[0], frozen.case.storage_energy_events),
            frozen.case.device_command_events,
        )
    request = cast(dict[str, object], envelope.get("request", {}))
    target = envelope.get("pcc_target")
    if envelope.get("research_version") == 1 and (
        request.get("scenario_type") == "cluster_coordination" or uses_recipe_fleet(request, target)
    ):
        recipe, revision = read_frozen_recipe(envelope)
        profiles = compile_recipe_profiles(recipe, revision)
        if request.get("scenario_type") == "cluster_coordination":
            return ClusterFleetProfile(profiles, recipe.cluster_import_limit_mw, 0.95, None, revision)
        selected = dict(profiles)[cast(str, request.get("region", "SC"))]
        target_pair = cast(tuple[float, float], tuple(cast(Iterable[float], target))) if target is not None else None
        return FleetProfile(selected.study, selected.region, selected.revision, target_pair)
    return load_frozen_input(envelope)
