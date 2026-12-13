"""Archive a finite single-grid backup executed through the native controller."""

from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel

from oilfield_energy.bootstrap.adapters.fleet_environment import observed_single_envelope
from oilfield_energy.modules.resources.contracts import DeviceState
from oilfield_energy.modules.studies.contracts import ExternalCycle
from oilfield_energy.workflows.single_execution.api import RenewablePacketPolicy, UnifiedSingleController
from oilfield_energy.workflows.single_execution.contracts import (
    UnifiedDomain,
    UnifiedPlanCertificate,
    UnifiedStep,
)

from .native_minute_archive import NativeMinuteArchive


class SingleNativeMinute(BaseModel, frozen=True):
    step: UnifiedStep
    plans: tuple[UnifiedPlanCertificate, ...]


def native_replay_domain(domain: UnifiedDomain) -> UnifiedDomain:
    """Keep an admitted finite suffix after a recorded, verified native cycle."""
    return domain.model_copy(
        update={
            "research": domain.research.model_copy(
                update={"retain_certified_external_successor": True},
            )
        }
    )


class SingleNativeReplay:
    def __init__(
        self,
        domain: UnifiedDomain,
        initial: DeviceState,
        archive_path: Path,
        renewable: RenewablePacketPolicy | None = None,
    ) -> None:
        if renewable is not None and not domain.finite_purchase_dispatch:
            raise ValueError("streamed feedback requires the installed finite purchase mode")
        replay = native_replay_domain(domain) if renewable is None else domain
        self.controller = UnifiedSingleController(replay, initial)
        self.renewable = renewable
        backup = domain.finite_backup
        self._checkpoints: set[int] = {row.minute for row in backup.checkpoints} if backup else set()
        self.archive = NativeMinuteArchive(archive_path, "single-native-minute-jsonl-gzip")
        self.domain_sha256 = sha256(replay.model_dump_json().encode("utf-8")).hexdigest()

    def advance(self, external: ExternalCycle, *, recorded: SingleNativeMinute | None = None) -> UnifiedStep:
        domain = self.controller.domain
        observed = observed_single_envelope(domain, external.samples[0])
        minute = external.start_second // 60
        packet = None
        failure = ""
        if recorded is not None:
            saved = recorded.step
            if (
                saved.step != minute or saved.simulation is None
                or saved.simulation.external != external
                or saved.external_continuation != "certified"
            ):
                raise ValueError(f"archived input or certification differs at minute {minute}")
            failure = saved.proposal_reason
            if saved.renewable_packet_admission is not None:
                packet = saved.renewable_packet_admission.proposal
        elif (
            self.renewable is not None
            and minute + 1 not in self._checkpoints
            and minute + 2 not in self._checkpoints
            and (basis := self.controller.renewable_packet_basis()) is not None
        ):
            try:
                packet = self.renewable.dispatch(minute, *basis)
            except (ValueError, RuntimeError, FloatingPointError) as error:
                failure = f"renewable candidate unavailable: {error}"
        row = self.controller.advance(
            observed,
            context_id=domain.context_id,
            target=(0.0, 0.0),
            proposal=None,
            proposal_failure=failure,
            external=external,
            sample_step_seconds=external.policy.step_seconds,
            renewable_packet=packet,
            renewable_revision=self.renewable.revise if recorded is None and self.renewable is not None else None,
            recorded_renewable_revisions=recorded.step.renewable_revisions if recorded is not None else None,
        )
        # After the first minute the retained plan is already in the journal.
        plans = tuple(self.controller.plans[1:] if row.step else self.controller.plans)
        entry = SingleNativeMinute(step=row, plans=plans)
        if recorded is not None and entry != recorded:
            raise ValueError(f"controller evidence differs at minute {minute}")
        self.archive.append(row.step, entry.model_dump_json())
        self.controller.release_persisted_history()
        return row
