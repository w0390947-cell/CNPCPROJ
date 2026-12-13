"""Rebuild a single-grid archive's external clock and signed meters from frozen inputs."""

import json
from hashlib import sha256
from pathlib import Path

from oilfield_energy.bootstrap.adapters.single_fleet_execution import display_forecast
from oilfield_energy.bootstrap.adapters.single_fleet_input import prepare_interval_profile
from oilfield_energy.modules.power_flow.api import (
    DailyLineMeter,
    SampledExchangeMonitor,
    metered_receiving_branches,
)
from oilfield_energy.modules.studies.api import generate_external_cycle
from oilfield_energy.modules.studies.contracts import ExternalCycle, SecondInputPolicy
from oilfield_energy.workflows.research_case.api import profile_energy_events
from oilfield_energy.workflows.research_case.contracts import NetworkResearchCase
from oilfield_energy.workflows.simulation.contracts import ResearchSimulationRequest
from oilfield_energy.workflows.simulation.prepared_fleet import FleetProfile
from oilfield_energy.workflows.single_execution.contracts import UnifiedDomain


class NativeMeterInputs:
    def __init__(
        self, path: Path, revision: str, domain: UnifiedDomain, minutes: int, windows: tuple[int, ...],
    ) -> None:
        raw = (path / "case.json").read_bytes()
        request_raw = (path / "submission.json").read_bytes()
        self.case_sha256 = sha256(raw).hexdigest()
        self.request_sha256 = sha256(request_raw).hexdigest()
        self.domain = domain
        self.case = case = NetworkResearchCase.model_validate_json(raw)
        submission = json.loads(request_raw)
        request = ResearchSimulationRequest.model_validate(submission["request"])
        study = case.fleet_profile
        backup = domain.finite_backup
        if (
            study is None or len(case.network.regions) != 1 or backup is None
            or len(backup.commands) != study.periods * study.step_minutes
            or not 0 < minutes <= len(backup.commands)
            or submission["expected_revision"] != revision or case.device_command_events
            or request.sample_step_seconds != 1 or request.disturbance is None
            or len(set(windows)) != len(windows)
        ):
            raise ValueError("requires one matching native study without command overrides")
        region = case.network.regions[0]
        events = profile_energy_events(study, region.id, case.storage_energy_events)
        _, port, identity = prepare_interval_profile(study, region, energy_events=events)
        if port.domain.network != domain.network:
            raise ValueError("network differs from frozen study")
        lines = study.daily_power_factor_lines
        required = metered_receiving_branches(domain.network, identity.branch_ids, lines)
        if not set(required) <= set(backup.required_receiving_branches):
            raise ValueError("archive lacks a required receiving direction")
        self.profile = display_forecast(
            FleetProfile(study, region, revision, None, case.execution_events, events), domain.network.buses,
        )
        self.availability = {d.id: d.available_mw for d in port.inputs.renewables}
        self.sampling = SecondInputPolicy(step_seconds=1, **request.disturbance.model_dump())
        keys = [line.branch_id for line in lines if line.flow_branch_id in identity.branch_ids]
        if "aggregate_pcc" in keys or len(set(keys)) != len(keys):
            raise ValueError("ambiguous station terminal identity")
        self.monitors: dict[str | None, tuple[SampledExchangeMonitor, ...]] = {
            key: tuple(SampledExchangeMonitor(0, minutes, w) for w in windows) for key in (None, *keys)
        }
        self.meter = DailyLineMeter(
            lines, domain.network, identity.branch_ids, study.start, minutes, exchange=self.monitors,
        )
        self.verified = 0

    def verify(self, minute: int, actual: ExternalCycle) -> None:
        expected = generate_external_cycle(
            self.profile, self.domain.devices, self.domain.network.buses, minute,
            policy=self.sampling, availability_by_id=self.availability,
            execution_events=self.case.execution_events,
            hold_baseline=self.domain.research.forecast_interpolation == "hold", record_closing_load=True,
        )
        if minute != self.verified or expected != actual:
            raise ValueError(f"archived external series differs from the frozen inputs at minute {minute}")
        self.verified += 1

    def result(self) -> dict[str, object]:
        return {
            "case_sha256": self.case_sha256, "request_sha256": self.request_sha256,
            "matched_external_minutes": self.verified, "lines": self.meter.result().model_dump(mode="json"),
            "sampled_exchange_import_positive": {
                "aggregate_pcc" if key is None else key: [m.result().model_dump(mode="json") for m in monitors]
                for key, monitors in self.monitors.items()
            },
        }
