"""Compose research input preparation, sealed versions and the existing job queue."""

import json
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Generic, Literal, TypeVar, cast
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from oilfield_energy.bootstrap.adapters.simulation_jobs import SimulationJobManager
from oilfield_energy.modules.reporting.api import public_record
from oilfield_energy.modules.studies.contracts import (
    DisturbanceSettings,
    ScenarioEvent,
    SecondInputPolicy,
)
from oilfield_energy.runtime.job_budget import JobQueueCapacityError
from oilfield_energy.runtime.retention import RetentionCapacityError
from oilfield_energy.workflows.research_case.api import (
    compose_case_from_versions,
    editor_energy_events,
    freeze,
    frozen_source,
    member_cases,
    profile_energy_events,
    tariff_values,
)
from oilfield_energy.workflows.research_case.contracts import (
    ClusterCaseSelection,
    ClusterSelection,
    FrozenCaseVersion,
    FrozenRegionVersion,
    Inspection,
    ResearchCase,
    ResearchQueueFull,
    ResearchStorageFull,
    SavedCase,
    StorageEnergyEvent,
    TariffCurve,
    TariffPreview,
)
from oilfield_energy.workflows.research_case.contracts_cluster_fleet import FrozenClusterFleetRun
from oilfield_energy.workflows.research_case.contracts_fleet import (
    FleetClusterLimits,
    SingleFleetProfile,
)
from oilfield_energy.workflows.research_case.contracts_hour import (
    FrozenFleetRun,
    FrozenHourRun,
    HourCaseOption,
    HourRunInput,
    HourRunSelection,
    HourStudyInput,
    HourStudyResult,
)
from oilfield_energy.workflows.research_case.contracts_inventory import (
    EmbeddedMemberSource,
    InventoryRegion,
    InventorySource,
    NetworkCaseEntry,
    NetworkInventory,
    NetworkResearchCase,
    OpenedResearchCase,
    execution_region_id,
)
from oilfield_energy.workflows.simulation.contracts import (
    ResearchSimulationRequest,
    SimulationRequestRecord,
)
from oilfield_energy.workflows.simulation.contracts_result import (
    ResearchRunIdentity,
    SimulationMetadata,
    SimulationResult,
)
from oilfield_energy.workflows.single_execution.contracts import SingleInitialPreview

from .adapters.cluster_fleet_inputs import ClusterFleetProfile, preview_cluster_member
from .adapters.local_operation import local_initial_preview
from .adapters.project_dataset import load_dataset
from .adapters.recipe_fleet import executable_recipe, uses_recipe_fleet
from .adapters.research_case import (
    compile_case,
    default_cases,
    inspect_case,
    resolve_hour_network,
    target_boundary,
    template,
)
from .adapters.research_catalog import ResearchCatalog, available_name, freeze_network
from .adapters.research_hour import verify_hour_inventory
from .adapters.runtime_versions import research_runtime
from .adapters.simulation_case import default_purchase_prices, profile_clock_hours
from .adapters.simulation_files import validate_json
from .adapters.simulation_input import load_simulation_input
from .adapters.single_archive_view import archived_single_result
from .adapters.single_fleet_execution import preview_fleet
from .adapters.single_fleet_input import (
    FleetProfile,
    fleet_economic_objective,
    fleet_from_hour,
    prepare_interval_profile,
    profile_load_events,
    validate_device_command_events,
    validate_execution_events,
    verify_fleet_profile,
)
from .adapters.source_snapshot import source_digest


class Experiment(BaseModel):
    """Read and accept metadata from clients and records predating retirement."""

    model_config = ConfigDict(extra="forbid")
    factor: str = Field(default="", max_length=160)
    comparison_factor: Literal[
        "none",
        "events",
        "storage_enabled",
        "scenario_type",
        "initial_energy",
        "curves",
        "network",
    ] = "none"

    @model_validator(mode="before")
    @classmethod
    def discard_retired_text(cls, value: object) -> object:
        # Existing clients and frozen runs may still carry these fields.
        if not isinstance(value, dict):
            return value
        return {
            key: item
            for key, item in cast(dict[object, object], value).items()
            if key not in {"question", "requirement", "criterion"}
        }


RequestRecord = TypeVar("RequestRecord", ResearchSimulationRequest, SimulationRequestRecord)


class _RunOptions(BaseModel, Generic[RequestRecord]):
    model_config = ConfigDict(extra="forbid")
    request: RequestRecord
    experiment: Experiment = Field(
        default_factory=Experiment, json_schema_extra={"deprecated": True}
    )
    parent_run_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    # With an explicit target the declared envelopes span the frozen forecast.
    pcc_target: tuple[float, float] | None = None
    expected_revision: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class CaseRunOptions(_RunOptions[ResearchSimulationRequest]):
    pass


class RunSpec(CaseRunOptions):
    revision: str = Field(pattern="^[a-f0-9]{64}$")


class FrozenRun(_RunOptions[SimulationRequestRecord]):
    revision: str = Field(pattern="^[a-f0-9]{64}$")
    case_id: str | None = None
    research_version: Literal[1] = 1
    case: ResearchCase
    code_sha256: str
    runtime_versions: dict[str, str] = Field(default_factory=dict)
    case_source_json: str | None = None
    curve_sha256: tuple[str, ...] = ()


class ResearchLab:
    def __init__(self, directory: Path, jobs: SimulationJobManager):
        self.directory = directory
        self.jobs = jobs
        self.catalog = ResearchCatalog(directory)

    def publish_default_cases(self) -> None:
        """Publish the full-day executable cases and keep their source revisions."""
        for case in default_cases():
            public = self._public_case(case)
            revision, raw = freeze(public)
            if (self.directory / f"{revision}.json").is_file():
                self.load(revision)
            else:
                self._save(revision, raw)
            saved = self.catalog.network_case(revision)
            if saved is None:
                self.catalog.create_network(revision, executable_recipe(public, revision), set)
            elif not self.catalog.has_user_edit(revision):
                studies = (
                    self._cluster_studies(saved) if saved.cluster_limits else (saved.fleet_profile,)
                )
                if saved.source_recipe_sha256 == revision and any(
                    study is not None and study.rolling_horizon_intervals is None
                    for study in studies
                ):
                    replacement = executable_recipe(public, revision).model_copy(
                        update={"title": saved.title}
                    )
                    self.catalog.attach_network_profiles(
                        ((revision, freeze_network(saved)[0], replacement),)
                    )

    def template(self, region: str, cluster: bool) -> dict[str, object]:
        return dict(public_record(template(region, cluster).model_dump(mode="json")))

    @staticmethod
    def default_tariff(start: datetime, periods: int) -> TariffPreview:
        minute = start.hour * 60 + start.minute
        if start.second or start.microsecond or minute + periods * 15 > 1440:
            raise ValueError("电价预览需要整分钟起点及同一仿真日内的完整区间")
        return TariffPreview(
            price_cny_per_mwh=default_purchase_prices(profile_clock_hours(start, 0, periods))
        )

    def load(self, digest: str) -> ResearchCase:
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("算例输入摘要格式无效")
        path = self.directory / f"{digest}.json"
        raw = path.read_bytes() if path.is_file() else self.catalog.read(digest)
        if sha256(raw).hexdigest() != digest:
            raise ValueError("算例内容与输入摘要不一致")
        return ResearchCase.model_validate_json(raw)

    def version(self, digest: str) -> dict[str, object]:
        if re.fullmatch(r"[a-f0-9]{64}", digest) and (self.directory / f"{digest}.json").is_file():
            return self.load(digest).model_dump(mode="json")
        network = self.catalog.network_case(digest)
        if network is not None and network.portable:
            return network.model_dump(mode="json")
        return self.load(digest).model_dump(mode="json")

    def _legacy_cases(self) -> Iterator[tuple[str, ResearchCase]]:
        for path in sorted(self.directory.glob("*.json")):
            if not re.fullmatch("[a-f0-9]{64}", path.stem):
                continue
            case = self.load(path.stem)
            public = self._public_case(case)
            revision = path.stem
            if public != case:
                revision, raw = freeze(public)
                if not (self.directory / f"{revision}.json").exists():
                    self._save(revision, raw)
            yield revision, public

    def _catalog_cases(
        self,
        cluster: bool | None,
        ids: dict[str, str] | None = None,
    ) -> Iterator[tuple[str, ResearchCase]]:
        known = self.catalog.entries() if ids is None else ids
        for digest, case in self._legacy_cases():
            if digest not in known and self._eligible(case, cluster):
                yield digest, case
        for digest in known:
            case = self.load(digest)
            if self._eligible(case, cluster):
                yield digest, case

    @staticmethod
    def _eligible(case: ResearchCase, cluster: bool | None) -> bool:
        if cluster is None:
            return True
        return (bool(case.members) or len(case.regions) == 3) if cluster else len(case.regions) == 1

    @staticmethod
    def _entry(case_id: str, digest: str, case: ResearchCase) -> SavedCase:
        first = case.regions[0]
        return SavedCase(
            case_id=case_id,
            title=case.title,
            input_sha256=digest,
            regions=tuple(area.region_id for area in case.regions),
            region_name=getattr(first, "region_name", first.region_id),
            start=first.start.isoformat(),
            intervals=first.intervals,
            interval_minutes=first.interval_minutes,
        )

    def cases(self, cluster: bool | None, *, local_editor: bool = False) -> dict[str, object]:
        ids = self.catalog.entries()
        published = self.catalog.network_entries()
        active_ids = {entry.case_id for entry in published}
        rows = {
            digest: self._entry(ids.get(digest, digest), digest, case).model_copy(
                update={"fixed_profile": True}
            )
            for digest, case in self._catalog_cases(None, ids)
            if ids.get(digest, digest) not in active_ids
            and (cluster is None or (len(case.regions) > 1) == cluster)
        }
        entries = list(rows.values())
        for entry in published:
            source = self.catalog.network_case(entry.case_id)
            if source is None or not (local_editor or source.portable):
                continue
            if cluster is not None and (len(entry.regions) > 1) != cluster:
                continue
            try:
                active = self._network_entry(entry.case_id, source)
            except (ValueError, FileNotFoundError):
                continue
            if active is not None:
                entries.append(active)
        return {"cases": sorted(entries, key=lambda row: (row.title, row.case_id))}

    def _network_entry(self, case_id: str, case: NetworkResearchCase) -> SavedCase | None:
        if case.cluster_limits is not None:
            study = self._cluster_studies(case)[0]
        else:
            profile = self._profile_data(case_id, case)
            if profile is None:
                return None
            study = profile[0]
        return SavedCase(
            case_id=case_id,
            title=case.title,
            input_sha256=freeze_network(case)[0],
            regions=tuple(self._region_key(value) for value in case.network.members),
            region_name=case.network.regions[0].title,
            start=study.start.isoformat(),
            intervals=study.periods,
            interval_minutes=study.step_minutes,
            fixed_profile=True,
            operating_rules=study.local_rules.version if study.local_rules else None,
        )

    def case(self, case_id: str, *, local_editor: bool = False) -> dict[str, object]:
        return self._editor_case(case_id, local_editor)[0].model_dump(mode="json")

    def open_editor_case(
        self,
        case_id: str,
        revision: str | None,
        *,
        local_editor: bool = False,
    ) -> OpenedResearchCase:
        if revision is None:
            case, _ = self._editor_case(case_id, local_editor)
            revision, _ = freeze_network(case)
        else:
            case = self.catalog.network_revision(case_id, revision)
            if case is None:
                case, _ = self._editor_case(case_id, local_editor)
                if freeze_network(case)[0] != revision:
                    raise KeyError(case_id)
            if not (case.portable or local_editor):
                raise KeyError(case_id)
        opened = self._editor_draft(case_id, case, revision)
        if opened.case.fleet_profile is None and opened.case.cluster_limits is None:
            raise ValueError("旧算例缺少仿真输入，请指定带时区的仿真起点后升级目录")
        return opened

    def _editor_draft(
        self, case_id: str, case: NetworkResearchCase, revision: str
    ) -> OpenedResearchCase:
        if case.cluster_limits is not None and case.member_cases:
            profiles: dict[str, SingleFleetProfile] = {}
            sources: list[EmbeddedMemberSource] = []
            energy_events: list[StorageEnergyEvent] = []
            for region, pin, member in zip(
                case.network.regions,
                case.member_cases,
                self._cluster_members(case),
                strict=True,
            ):
                assert member.fleet_profile is not None
                profiles[region.id] = member.fleet_profile
                if case.storage_energy_events is None:
                    energy_events.extend(
                        profile_energy_events(
                            member.fleet_profile, region.id, member.storage_energy_events
                        )
                    )
                sources.append(
                    EmbeddedMemberSource(
                        region=region.id,
                        case_id=pin.case_id,
                        input_sha256=pin.input_sha256,
                        title=member.title,
                    )
                )
            case = case.model_copy(
                update={
                    "member_cases": [],
                    "region_profiles": profiles,
                    "member_sources": tuple(sources),
                    "storage_energy_events": tuple(energy_events)
                    if case.storage_energy_events is None
                    else case.storage_energy_events,
                }
            )
        elif case.fleet_profile is None and len(case.network.regions) == 1 and len(case_id) == 32:
            archived = self._profile_data(case_id, case)
            if archived is not None:
                case = case.model_copy(update={"fleet_profile": archived[0]})
        return OpenedResearchCase(input_sha256=revision, case=editor_energy_events(case))

    def _editor_case(
        self, case_id: str, local_editor: bool
    ) -> tuple[NetworkResearchCase, str | None]:
        network = self.catalog.network_case(case_id)
        if network is not None:
            if not (network.portable or local_editor):
                raise KeyError(case_id)
            historical = (
                case_id
                if case_id == network.source_recipe_sha256
                and not self.catalog.has_user_edit(case_id)
                else None
            )
            return network, historical
        digest = self.catalog.digest(case_id)
        return executable_recipe(self._public_case(self.load(digest)), digest), digest

    def _hour_profile(self, case_id: str) -> tuple[HourStudyResult, bytes] | None:
        if not re.fullmatch(r"[a-f0-9]{32}", case_id):
            raise KeyError(case_id)
        path = self.directory / "hourly" / case_id / "current.json"
        if not path.is_file():
            return None
        result = HourStudyResult.model_validate_json(path.read_bytes())
        if (
            result.case_id != case_id
            or not self.catalog.has_network_revision(case_id, result.source_input_sha256)
            or not result.passed
        ):
            raise ValueError("小时验证结果与已保存算例不一致")
        inputs = path.parent / result.study_input_sha256 / "inputs.json"
        raw = inputs.read_bytes()
        if sha256(raw).hexdigest() != result.study_input_sha256:
            raise ValueError("小时验证的输入摘要校核失败")
        return result, raw

    def hour_study(self, case_id: str) -> dict[str, object] | None:
        profile = self._hour_profile(case_id)
        return profile[0].model_dump(mode="json") if profile else None

    def hour_case_options(self) -> list[HourCaseOption]:
        rows: list[HourCaseOption] = []
        for entry in self.catalog.network_entries():
            if len(entry.regions) != 1 or len(entry.case_id) != 32:
                continue
            profile = self._hour_profile(entry.case_id)
            if profile is not None:
                result, _ = profile
                source = self.catalog.network_revision(entry.case_id, result.source_input_sha256)
                if source is None:
                    continue
                rows.append(
                    HourCaseOption(
                        case_id=entry.case_id,
                        title=source.title,
                        input_sha256=result.study_input_sha256,
                        start=result.start,
                        regions=tuple(source.network.members),
                    )
                )
        return sorted(rows, key=lambda row: (row.title, row.case_id))

    def submit_hour_case(self, case_id: str, payload: bytes) -> dict[str, object]:
        selection = HourRunSelection.model_validate_json(validate_json(payload))
        profile = self._hour_profile(case_id)
        if profile is None:
            raise KeyError(case_id)
        previous, raw = profile
        source = self.catalog.network_revision(case_id, previous.source_input_sha256)
        if source is None:
            raise KeyError(case_id)
        if selection.input_sha256 != previous.study_input_sha256:
            raise ValueError("小时验证输入已更新，请刷新算例列表")
        study = HourStudyInput.model_validate_json(raw)
        if (
            study.source_case_id != case_id
            or study.source_input_sha256 != previous.source_input_sha256
        ):
            raise ValueError("小时验证输入的算例身份不一致")
        verify_hour_inventory(study, source)
        request = ResearchSimulationRequest(
            name=f"{source.title} · 1 小时调度"[:80],
            region=execution_region_id(source.network.members[0]),
            steps=4,
        )
        envelope = FrozenHourRun(
            request=request.model_dump(mode="json"),
            study_json=raw.decode("utf-8"),
            study_input_sha256=previous.study_input_sha256,
            code_sha256=source_digest(),
            runtime_versions=research_runtime(),
        )
        try:
            return self.jobs.create(request, research=envelope.model_dump(mode="json")).model_dump(
                mode="json"
            )
        except JobQueueCapacityError as exc:
            raise ResearchQueueFull(str(exc)) from exc
        except RetentionCapacityError as exc:
            raise ResearchStorageFull(str(exc)) from exc

    def hour_run_result(self, job_id: str) -> dict[str, object]:
        self.jobs.require_web_visible(job_id)
        if self.jobs.get(job_id).result_kind != "hourly_dispatch":
            raise KeyError(job_id)
        return HourStudyResult.model_validate_json(self.jobs.read_result(job_id)).model_dump(
            mode="json"
        )

    def archived_result(self, job_id: str) -> SimulationResult | None:
        if self.jobs.get(job_id).result_kind != "hourly_dispatch":
            return None
        record = self.jobs.hour_record(job_id)
        prepared = self.hour_run_input(job_id)
        result = HourStudyResult.model_validate_json(self.jobs.read_result(job_id))
        if result.study_input_sha256 != record.study_input_sha256:
            raise ValueError("archived result does not match the frozen input")
        projected = archived_single_result(
            record, prepared.study, result, self.jobs.get(job_id).updated_at
        )
        projected["metadata"] = SimulationMetadata.model_validate(projected["metadata"])
        return SimulationResult.model_validate(projected)

    def hour_run_input(self, job_id: str) -> HourRunInput:
        frozen = self.jobs.hour_record(job_id)
        raw = frozen.study_json.encode("utf-8")
        if sha256(raw).hexdigest() != frozen.study_input_sha256:
            raise ValueError("冻结输入与小时调度任务的摘要不一致")
        study = HourStudyInput.model_validate_json(raw)
        network = resolve_hour_network(study.network)
        return HourRunInput(
            simulation_id=job_id,
            name=ResearchSimulationRequest.model_validate(frozen.request).name,
            study_input_sha256=frozen.study_input_sha256,
            study=study,
            active_branch_ids=tuple(branch.branch_id for branch in network.branches),
        )

    def copy_name(self, title: str) -> dict[str, object]:
        occupied = {case.title for _, case in self._catalog_cases(None)}
        occupied.update(entry.title for entry in self.catalog.network_entries())
        return {"title": available_name(title, occupied, copy=True)}

    def create_case(
        self, case_id: str, raw: bytes, composed: bool, *, local_editor: bool = False
    ) -> SavedCase | NetworkCaseEntry:
        if not re.fullmatch(r"[a-f0-9]{32}", case_id):
            raise ValueError("新算例编号格式无效")
        if composed:
            selection = ClusterSelection.model_validate_json(validate_json(raw))
            network_case = self._compose_models(
                selection.revisions,
                selection.title,
                selection.cluster_import_limit_mw,
                local_editor,
                tariff=selection.tariff,
            )
        else:
            canonical = validate_json(raw)
            data = json.loads(canonical)
            if (
                isinstance(data, dict)
                and cast(dict[str, object], data).get("version") == "research-network-v1"
            ):
                network_case = NetworkResearchCase.model_validate(data)
            else:
                recipe = self._validated(ResearchCase.model_validate_json(canonical))
                network_case = executable_recipe(recipe, freeze(recipe)[0])
        network_case = editor_energy_events(network_case)
        self._validate_editor_case(network_case, local_editor)
        saved_entry = self.catalog.create_network(
            case_id, network_case, lambda: {item.title for _, item in self._legacy_cases()}
        )
        if network_case.portable:
            saved = self.catalog.network_case(case_id)
            assert saved is not None
            active = self._network_entry(case_id, saved)
            if active is not None:
                return active
        return saved_entry

    def update_case(
        self,
        case_id: str,
        expected: str,
        raw: bytes,
        *,
        local_editor: bool = False,
    ) -> OpenedResearchCase:
        original, _ = self._editor_case(case_id, local_editor)
        case = NetworkResearchCase.model_validate_json(validate_json(raw))
        if case.portable != original.portable:
            raise ValueError("修改原算例时须保留其访问范围")
        if (
            original.fleet_profile is None
            and case.cluster_limits is None
            and case.fleet_profile is None
        ):
            case = self._editor_draft(case_id, case, expected).case
        case = editor_energy_events(case)
        self._validate_editor_case(case, local_editor)
        digest, saved = self.catalog.update_network(
            case_id,
            expected,
            original,
            case,
            lambda: {item.title for _, item in self._legacy_cases()},
        )
        return self._editor_draft(case_id, saved, digest)

    def _validate_editor_case(self, network_case: NetworkResearchCase, local_editor: bool) -> None:
        if not (local_editor or network_case.portable):
            raise ValueError("含现场原名的算例仅支持本机编辑器保存")
        network_case.require_simulation_input()
        events = self._case_events(network_case)
        if (
            len(events)
            + len(network_case.execution_events)
            + len(network_case.storage_energy_events or ())
            + len(network_case.device_command_events)
        ) > 20:
            raise ValueError("每个算例最多可保存 20 个事件，请先调整事件编排")
        if network_case.fleet_profile is not None:
            region = network_case.network.regions[0]
            profile_load_events(network_case.fleet_profile, self._region_key(region.id), events)
            validate_execution_events(
                network_case.fleet_profile, region.id, network_case.execution_events
            )
            validate_device_command_events(
                network_case.fleet_profile, region.id, network_case.device_command_events
            )
            profile_energy_events(
                network_case.fleet_profile, region.id, network_case.storage_energy_events
            )
            prepare_interval_profile(network_case.fleet_profile, region)
        if network_case.cluster_limits is not None:
            for region, study in zip(
                network_case.network.regions, self._cluster_studies(network_case), strict=True
            ):
                profile_load_events(study, self._region_key(region.id), events)
                validate_execution_events(study, region.id, network_case.execution_events)
                validate_device_command_events(study, region.id, network_case.device_command_events)
                profile_energy_events(study, region.id, network_case.storage_energy_events)
                prepare_interval_profile(study, region)

    def region_versions(self) -> dict[str, object]:
        versions: dict[str, FrozenRegionVersion] = {}
        for revision, case in self._catalog_cases(cluster=False):
            area = case.regions[0]
            versions[revision] = FrozenRegionVersion(
                region=area.region_id,
                title=case.title,
                revision=revision,
                region_name=getattr(area, "region_name", area.region_id),
            )
        return {"versions": [version.model_dump() for version in versions.values()]}

    def case_versions(self, cluster: bool | None) -> dict[str, object]:
        versions: dict[str, FrozenCaseVersion] = {}
        for revision, case in self._catalog_cases(cluster):
            first = case.regions[0]
            versions[revision] = FrozenCaseVersion(
                revision=revision,
                title=case.title,
                regions=tuple(area.region_id for area in case.regions),
                start=first.start.isoformat(),
                intervals=first.intervals,
                interval_minutes=first.interval_minutes,
            )
        return {
            "versions": [
                version.model_dump()
                for version in sorted(versions.values(), key=lambda row: (row.title, row.revision))
            ]
        }

    def compose(self, raw: bytes) -> ResearchCase:
        selection = ClusterSelection.model_validate_json(validate_json(raw))
        return compose_case_from_versions(selection, [self.load(r) for r in selection.revisions])

    def compose_cases(self, raw: bytes, *, local_editor: bool = False) -> NetworkResearchCase:
        chosen = ClusterCaseSelection.model_validate_json(validate_json(raw))
        return self._compose_models(
            chosen.case_ids, chosen.title, chosen.cluster_import_limit_mw, local_editor
        )

    def _compose_models(
        self,
        keys: tuple[str, ...],
        title: str,
        limit: float,
        local_editor: bool,
        *,
        tariff: TariffCurve | None = None,
    ) -> NetworkResearchCase:
        members = tuple(self._editor_case(key, local_editor)[0] for key in keys)
        regions: list[InventoryRegion] = []
        studies: dict[str, SingleFleetProfile] = {}
        sources: dict[tuple[str, str], InventorySource] = {}
        references: list[EmbeddedMemberSource] = []
        for key, member in zip(keys, members, strict=True):
            if len(member.network.regions) != 1:
                raise ValueError("集群成员须为单微网算例")
            stored = self._profile_data(key, member)
            if stored is None:
                raise ValueError("集群成员缺少仿真输入")
            region = member.network.regions[0]
            if self._region_key(region.id) in {self._region_key(item) for item in studies}:
                raise ValueError("集群不能重复选择同一区域")
            regions.append(region)
            studies[region.id] = stored[0]
            references.append(
                EmbeddedMemberSource(
                    region=region.id,
                    case_id=key,
                    input_sha256=freeze_network(member)[0],
                    title=member.title,
                )
            )
            for source in member.network.sources:
                sources[(source.filename, source.sha256)] = source
        if (
            len(
                {(row.start.isoformat(), row.periods, row.step_minutes) for row in studies.values()}
            )
            != 1
        ):
            raise ValueError("集群成员须有一致的仿真起点和时域")
        if tariff is not None:
            prices = tariff_values(tariff, next(iter(studies.values())).periods)
            studies = {
                key: study.model_copy(update={"purchase_price": prices})
                for key, study in studies.items()
            }
        return editor_energy_events(
            NetworkResearchCase(
                version="research-network-v1",
                title=title,
                network=NetworkInventory(
                    version="network-inventory-v1",
                    title=title,
                    members=list(studies),
                    regions=regions,
                    sources=list(sources.values()),
                    ties=[],
                ),
                member_cases=[],
                region_profiles=studies,
                member_sources=tuple(references),
                cluster_limits=FleetClusterLimits(
                    import_limit_mw=limit,
                    min_power_factor=0.95,
                    source="成员按各自 PCC 运行，联合约束由集群算例声明。",
                ),
                portable=all(member.portable for member in members),
                events=tuple(
                    event.model_copy(
                        update={
                            "event_id": uuid5(NAMESPACE_URL, f"{region.id}/{event.event_id}").hex,
                        }
                    )
                    for region, member in zip(regions, members, strict=True)
                    for event in member.events or ()
                ),
                execution_events=tuple(
                    event.model_copy(
                        update={
                            "event_id": uuid5(NAMESPACE_URL, f"{region.id}/{event.event_id}").hex,
                        }
                    )
                    for region, member in zip(regions, members, strict=True)
                    for event in member.execution_events
                ),
                device_command_events=tuple(
                    event.model_copy(
                        update={
                            "event_id": uuid5(NAMESPACE_URL, f"{region.id}/{event.event_id}").hex
                        }
                    )
                    for region, member in zip(regions, members, strict=True)
                    for event in member.device_command_events
                ),
                storage_energy_events=tuple(
                    event.model_copy(
                        update={
                            "event_id": uuid5(NAMESPACE_URL, f"{region.id}/{event.event_id}").hex
                        }
                    )
                    for region, member in zip(regions, members, strict=True)
                    for event in profile_energy_events(
                        studies[region.id], region.id, member.storage_energy_events
                    )
                ),
            )
        )

    def inspect_selection(self, raw: bytes, period: int, publish: bool) -> dict[str, object]:
        return self._inspect(self.compose(raw), period, publish)

    def inspect(
        self,
        raw: bytes,
        period: int,
        publish: bool,
        expected_revision: str | None = None,
    ) -> dict[str, object]:
        validated = ResearchCase.model_validate_json(validate_json(raw))
        return self._inspect(validated, period, publish, expected_revision)

    def _inspect(
        self,
        validated: ResearchCase,
        period: int,
        publish: bool,
        expected_revision: str | None = None,
    ) -> dict[str, object]:
        recipe = self._validated(validated)
        physical = compile_case(recipe)
        digest, canonical = freeze(recipe)
        if expected_revision is not None and expected_revision != digest:
            try:
                canonical = frozen_source(recipe, expected_revision)
            except ValueError as exc:
                raise ValueError(f"{recipe.regions[0].region_id} 的输入与所选算例输入不符") from exc
            digest = expected_revision
        preview = Inspection.model_validate(
            {
                "revision": digest,
                "regions": inspect_case(physical, period),
                "steps": len(physical.time_hours),
            }
        )
        if publish:
            for member_digest, _, raw in self._missing_members(recipe):
                self._save(member_digest, raw)
            self._save(digest, canonical)
        return preview.model_dump(mode="json")

    def _validated(self, validated: ResearchCase) -> ResearchCase:
        recipe = self._public_case(validated)
        if (
            recipe.regions[0].region_id != validated.regions[0].region_id
            and recipe.version == "research-case-custom-v1"
        ):
            raise ValueError("自建区域编号包含项目保留名称，请更换编号")
        if recipe.version == "research-case-v1" and recipe.template_sha256 != load_dataset()[1]:
            raise ValueError("模板来源摘要与本服务安装的项目数据不一致")
        if any(m.template_sha256 is not None for m in recipe.members):
            installed = load_dataset()[1]
            if any(m.template_sha256 not in (None, installed) for m in recipe.members):
                raise ValueError("成员模板来源摘要与本服务安装的项目数据不一致")
        return recipe

    def _missing_members(self, recipe: ResearchCase) -> Iterator[tuple[str, str, bytes]]:
        if not recipe.members:
            return
        for pin, single in zip(recipe.members, member_cases(recipe), strict=True):
            try:
                self.load(pin.revision)
            except FileNotFoundError:
                yield pin.revision, single.title, frozen_source(single, pin.revision)

    @staticmethod
    def _public_case(case: ResearchCase) -> ResearchCase:
        return ResearchCase.model_validate_json(
            json.dumps(public_record(case.model_dump(mode="json")))
        )

    def _save(self, digest: str, canonical: bytes) -> None:
        self.directory.mkdir(exist_ok=True, parents=True)
        with NamedTemporaryFile(dir=self.directory, delete=False) as f:
            path = Path(f.name)
            try:
                f.write(canonical)
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                f.close()
                path.unlink(missing_ok=True)
                raise
        try:
            os.replace(path, self.directory / f"{digest}.json")
        finally:
            path.unlink(missing_ok=True)

    @staticmethod
    def _region_key(region: str) -> str:
        return execution_region_id(region)

    @classmethod
    def _case_events(cls, case: NetworkResearchCase) -> list[ScenarioEvent]:
        return [
            ScenarioEvent.model_validate(
                {
                    **event.model_dump(),
                    "target": cls._region_key(event.target),
                }
            )
            for event in case.events or ()
        ]

    @classmethod
    def _with_case_events(
        cls, case: NetworkResearchCase, options: CaseRunOptions
    ) -> CaseRunOptions:
        if case.events is None and not case.execution_events:
            return options
        events = options.request.events if case.events is None else cls._case_events(case)
        if case.events is not None and options.request.events and options.request.events != events:
            raise ValueError("负荷事件须与已保存算例的编排一致")
        step = options.request.sample_step_seconds
        if any(
            event.start_second % step or event.end_second % step for event in case.execution_events
        ):
            step = 1
        request = ResearchSimulationRequest.model_validate(
            {
                **options.request.model_dump(),
                "events": events,
                "sample_step_seconds": step,
            }
        )
        return options.model_copy(update={"request": request})

    def _profile_data(
        self, case_id: str, source: NetworkResearchCase
    ) -> tuple[SingleFleetProfile, bytes, str] | None:
        if source.fleet_profile is not None:
            study = source.fleet_profile
            verify_fleet_profile(study, source.network.regions[0])
            data = study.model_dump_json().encode("utf-8")
            return study, data, sha256(data).hexdigest()
        profile = (
            self._hour_profile(case_id)
            if len(case_id) == 32 and len(source.network.regions) == 1
            else None
        )
        if profile is None:
            return None
        result, raw = profile
        old = HourStudyInput.model_validate_json(raw)
        verify_hour_inventory(old, source)
        return fleet_from_hour(old), raw, result.study_input_sha256

    def _cluster_members(self, case: NetworkResearchCase) -> tuple[NetworkResearchCase, ...]:
        aligned: list[NetworkResearchCase] = []
        axes: set[tuple[str, int, int]] = set()
        for pin in case.member_cases:
            member = self.catalog.network_revision(pin.case_id, pin.input_sha256)
            if member is None or member.fleet_profile is None:
                raise ValueError("每个集群成员须引用其已保存的仿真输入")
            study = member.fleet_profile
            axes.add((study.start.isoformat(), study.periods, study.step_minutes))
            aligned.append(member)
        if len(aligned) < 2 or len(axes) != 1:
            raise ValueError("集群成员须有一致的仿真起点和时域")
        return tuple(aligned)

    def _cluster_studies(self, source: NetworkResearchCase) -> tuple[SingleFleetProfile, ...]:
        if source.region_profiles:
            studies = tuple(source.region_profiles[r.id] for r in source.network.regions)
        else:
            studies = tuple(member.fleet_profile for member in self._cluster_members(source))
        if any(study is None for study in studies):
            raise ValueError("集群成员缺少仿真输入")
        aligned = tuple(study for study in studies if study is not None)
        if len({s.local_rules is not None for s in aligned}) > 1:
            raise ValueError("同一集群须选择同一种调度方式的成员")
        if len({(row.start.isoformat(), row.periods, row.step_minutes) for row in aligned}) != 1:
            raise ValueError("集群成员须有一致的仿真起点和时域")
        return aligned

    @staticmethod
    def _verify_selected_revision(expected: str | None, *accepted: str | None) -> None:
        if expected is not None and expected not in accepted:
            raise ValueError("所选算例的输入版本已更新，请重新打开页面并选择最新算例。")

    def _freeze_fleet_cluster(
        self,
        case_id: str,
        source: NetworkResearchCase,
        options: CaseRunOptions,
        historical_revision: str | None,
    ) -> FrozenClusterFleetRun:
        studies = self._cluster_studies(source)
        if studies[0].local_rules and source.device_command_events:
            raise ValueError("现行运行按站内规则执行，设备 P/Q 候选指令仅适用于优化任务")
        members = self._cluster_members(source) if source.member_cases else ()
        revision = freeze_network(source)[0]
        self._verify_selected_revision(options.expected_revision, revision, historical_revision)
        request = options.request
        names = {self._region_key(region.id) for region in source.network.regions}
        if len(names) != len(source.network.regions):
            raise ValueError("集群成员在运行编号转换后重名，请调整成员编号后再运行")
        if studies[0].local_rules is None:
            request.validate_joint_formulation()
        if (
            request.scenario_type != "cluster_coordination"
            or request.steps != studies[0].periods
            or request.region not in names
            or options.pcc_target is not None
            or any(event.target not in names for event in request.events)
        ):
            raise ValueError("集群运行须匹配成员、时域及可用的运行条件")
        for region, study in zip(source.network.regions, studies, strict=True):
            profile_load_events(study, self._region_key(region.id), request.events)
            profile_energy_events(study, region.id, source.storage_energy_events)
            validate_device_command_events(study, region.id, source.device_command_events)
        if options.parent_run_id:
            self.record(options.parent_run_id, local_editor=True)
        frozen = FrozenClusterFleetRun(
            case_id=case_id,
            revision=revision,
            case=source,
            member_inputs=members,
            selected_revision=options.expected_revision,
            request=request.model_dump(mode="json"),
            parent_run_id=options.parent_run_id,
            code_sha256=source_digest(),
            runtime_versions=research_runtime(),
        )
        return frozen

    def _fleet_input(
        self,
        case_id: str,
        source: NetworkResearchCase,
        options: CaseRunOptions,
        historical_revision: str | None,
    ) -> tuple[FleetProfile, FrozenFleetRun]:
        stored = self._profile_data(case_id, source)
        if stored is None:
            raise ValueError("算例缺少可运行的仿真输入，请补齐后保存")
        study, raw, digest = stored
        if study.local_rules and (options.pcc_target is not None or source.device_command_events):
            raise ValueError("现行运行按站内规则执行，外部跟踪目标和候选指令仅适用于优化任务")
        revision = freeze_network(source)[0]
        self._verify_selected_revision(
            options.expected_revision, revision, historical_revision, digest
        )
        request = options.request
        region = source.network.regions[0]
        if study.local_rules and request.solver.single_solve_seconds is not None:
            raise ValueError("单微网分级预算仅适用于优化任务")
        if study.local_rules and request.solver.single_objective is not None:
            raise ValueError("单微网经济目标仅适用于优化任务")
        if (
            request.scenario_type != "single_microgrid"
            or request.region != self._region_key(region.id)
            or request.steps != study.periods
            or request.single_boundary
            or request.single_research
            or request.patent2_case is not None
        ):
            raise ValueError(
                "fixed fleet profile requires its declared clock, forecasts and scenario options"
            )
        profile_load_events(study, request.region, request.events)
        validate_device_command_events(study, region.id, source.device_command_events)
        energy_events = profile_energy_events(study, region.id, source.storage_energy_events)
        return FleetProfile(
            study,
            region,
            revision,
            options.pcc_target,
            source.execution_events,
            energy_events,
            source.device_command_events,
        ), FrozenFleetRun(
            case_id=case_id,
            revision=revision,
            case=source,
            selected_revision=options.expected_revision,
            request=request.model_dump(mode="json"),
            parent_run_id=options.parent_run_id,
            pcc_target=options.pcc_target,
            profile_json=raw.decode("utf-8"),
            profile_sha256=digest,
            code_sha256=source_digest(),
            runtime_versions=research_runtime(),
        )

    def submit_case(
        self, case_id: str, raw: bytes, *, local_editor: bool = False
    ) -> dict[str, object]:
        options = CaseRunOptions.model_validate_json(validate_json(raw))
        source, historical_revision = self._editor_case(case_id, local_editor)
        options = self._with_case_events(source, options)
        if source.cluster_limits is not None:
            frozen = self._freeze_fleet_cluster(case_id, source, options, historical_revision)
            return self._queue_run(
                options.request, frozen.model_dump(mode="json", exclude={"experiment"})
            )
        if source.fleet_profile is None or source.fleet_profile.local_rules is None:
            solver = options.request.solver
            objective = fleet_economic_objective(
                source.network.regions[0].id, solver.single_objective
            )
            options = options.model_copy(
                update={
                    "request": options.request.model_copy(
                        update={
                            "solver": solver.model_copy(
                                update={
                                    "quality_policy": "quality-first-v1",
                                    "single_objective": "purchased_energy"
                                    if objective == "purchased_energy"
                                    else solver.single_objective,
                                }
                            ),
                        }
                    )
                }
            )
        _, frozen = self._fleet_input(case_id, source, options, historical_revision)
        if options.parent_run_id:
            self.record(options.parent_run_id, local_editor=local_editor)
        return self._queue_run(
            options.request, frozen.model_dump(mode="json", exclude={"experiment"})
        )

    def submit(self, raw: bytes) -> dict[str, object]:
        spec = RunSpec.model_validate_json(validate_json(raw))
        network = self.catalog.network_case(spec.revision)
        if network is not None and freeze_network(network)[0] == spec.revision:
            return self.submit_case(
                spec.revision, spec.model_dump_json(exclude={"revision"}).encode()
            )
        return self._submit(spec, self.catalog.entries().get(spec.revision, spec.revision))

    def single_initial_preview(
        self,
        case_id: str,
        revision: str,
        raw: bytes,
        *,
        local_editor: bool = False,
    ) -> SingleInitialPreview:
        options = CaseRunOptions.model_validate_json(validate_json(raw))
        source, historical_revision = self._editor_case(case_id, local_editor)
        options = self._with_case_events(source, options)
        if source.cluster_limits is not None:
            joint = self._freeze_fleet_cluster(case_id, source, options, historical_revision)
            self._verify_selected_revision(revision, joint.revision, historical_revision)
            cluster = load_simulation_input(joint.model_dump(mode="json"))
            assert isinstance(cluster, ClusterFleetProfile)
            request = options.request
            setting = request.disturbance or DisturbanceSettings()
            selected = dict(cluster.profiles)[request.region]
            if selected.study.local_rules:
                study = profile_load_events(selected.study, request.region, request.events)
                return local_initial_preview(
                    replace(selected, study=study),
                    request.region,
                    revision,
                    SecondInputPolicy(
                        step_seconds=request.sample_step_seconds, **setting.model_dump()
                    ),
                    cluster=True,
                )
            preview = preview_cluster_member(
                cluster,
                request.region,
                storage_enabled=request.storage_enabled,
                solver_seconds=request.solver.time_limit_seconds,
                external_policy=SecondInputPolicy(
                    step_seconds=request.sample_step_seconds, **setting.model_dump()
                ),
                events=tuple(request.events),
            )
            return preview.model_copy(update={"revision": revision})
        profile, frozen = self._fleet_input(case_id, source, options, historical_revision)
        self._verify_selected_revision(
            revision, frozen.revision, historical_revision, frozen.profile_sha256
        )
        request = options.request
        effective = profile_load_events(profile.study, request.region, request.events)
        disturbance = request.disturbance or (
            DisturbanceSettings() if effective.safe_start else None
        )
        policy = (
            SecondInputPolicy(step_seconds=request.sample_step_seconds, **disturbance.model_dump())
            if disturbance is not None
            else None
        )
        if effective.local_rules:
            return local_initial_preview(
                replace(profile, study=effective),
                request.region,
                revision,
                policy
                or SecondInputPolicy(
                    step_seconds=request.sample_step_seconds, load_fraction=0, renewable_fraction=0
                ),
                cluster=False,
            )
        return preview_fleet(
            replace(profile, study=effective, revision=revision),
            region=request.region,
            storage_enabled=request.storage_enabled,
            external_policy=policy,
            solver_seconds=request.solver.single_quality_policy().solve_seconds[0],
        )

    @staticmethod
    def _prepare_request(spec: RunSpec, recipe: ResearchCase) -> ResearchSimulationRequest:
        request = spec.request
        if request.scenario_type == "cluster_coordination":
            request.validate_joint_formulation()
        if request.patent2_case is not None:
            raise ValueError("研发实验需要独立的通用任务身份")
        regions = {r.region_id for r in recipe.regions}
        if request.region not in regions or request.steps != recipe.regions[0].intervals:
            raise ValueError("运行区域或计划时段数与已保存的算例输入不一致")
        if spec.pcc_target is not None:
            fleet_recipe = uses_recipe_fleet(request.model_dump(mode="json"), spec.pcc_target)
            if (
                request.scenario_type != "single_microgrid"
                or request.single_boundary
                or (request.events and not fleet_recipe)
            ):
                raise ValueError("外部 PCC 目标需要单区域执行及兼容的运行条件")
            if not request.events:
                boundary = target_boundary(
                    recipe, request.region, spec.pcc_target, request.disturbance
                )
                request = ResearchSimulationRequest.model_validate(
                    {**request.model_dump(), "single_boundary": boundary}
                )
        if recipe.members:
            if request.scenario_type != "cluster_coordination":
                raise ValueError("自组合集群只支持正常集群协调实验")
        elif request.scenario_type != "single_microgrid" and regions != {
            "SC",
            "YA_B",
            "YA_C",
        }:
            raise ValueError("集群实验需要 SC、YA_B 和 YA_C")
        start = recipe.regions[0].start
        first_minute = start.hour * 60 + start.minute
        for event in request.events:
            begin, end = event.clock_window(first_minute)
            invalid_window = event.time_axis == "clock_minute" and (
                begin < first_minute
                or end > first_minute + request.steps * 15
                or not any(
                    begin <= tick < end
                    for tick in range(first_minute, first_minute + 15 * request.steps, 15)
                )
            )
            if event.target not in regions or invalid_window:
                raise ValueError(f"事件 {event.event_id} 超出运行区域或时间范围")
        return request

    def _submit(self, spec: RunSpec, case_id: str) -> dict[str, object]:
        recipe = self.load(spec.revision)
        request = self._prepare_request(spec, recipe)
        if spec.parent_run_id:
            self.record(spec.parent_run_id)
        envelope = FrozenRun(
            case_id=case_id,
            revision=spec.revision,
            case=recipe,
            request=SimulationRequestRecord.model_validate(request.model_dump()),
            parent_run_id=spec.parent_run_id,
            pcc_target=spec.pcc_target,
            code_sha256=source_digest(),
            runtime_versions=research_runtime(),
            curve_sha256=tuple(sha256(c.csv.encode("utf-8")).hexdigest() for c in recipe.curves),
        ).model_dump(mode="json", exclude={"case_source_json", "experiment"})
        return self._queue_run(request, envelope)

    def _queue_run(
        self, request: ResearchSimulationRequest, envelope: dict[str, object]
    ) -> dict[str, object]:
        try:
            return self.jobs.create(request, research=envelope).model_dump(mode="json")
        except JobQueueCapacityError as exc:
            raise ResearchQueueFull(str(exc)) from exc
        except RetentionCapacityError as exc:
            raise ResearchStorageFull(str(exc)) from exc

    def record(self, job_id: str, *, local_editor: bool = False) -> dict[str, object]:
        for read in (self.jobs.cluster_fleet_record, self.jobs.fleet_record):
            frozen = read(job_id)
            if frozen is not None:
                if not (local_editor or frozen.case.portable):
                    raise KeyError(job_id)
                data = frozen.model_dump(mode="json")
                data["experiment"] = Experiment.model_validate(frozen.experiment).model_dump(
                    mode="json"
                )
                return data
        return self._public_run(self.jobs.research_record(job_id))

    def verify_fleet_result(
        self,
        job_id: str,
        result: SimulationResult,
        selected_case: str | None,
        selected_revision: str | None,
    ) -> bool:
        frozen = self.jobs.fleet_record(job_id) or self.jobs.cluster_fleet_record(job_id)
        if frozen is None:
            if selected_case is not None or result.metadata.research_run is not None:
                raise RuntimeError("结果身份核对失败，任务缺少对应的冻结算例记录。")
            return False
        if selected_case is not None:
            # A legacy recipe can be submitted using its catalog revision.
            accepted = (frozen.selected_revision or frozen.revision, frozen.revision)
            if selected_case != frozen.case_id or selected_revision not in accepted:
                raise RuntimeError("结果身份核对失败，任务与提交时选择的算例或版本不一致。")
        identity = ResearchRunIdentity(
            simulation_id=job_id,
            case_id=frozen.case_id,
            case_revision=frozen.revision,
        )
        metadata = result.metadata
        request = SimulationRequestRecord.model_validate(frozen.request)
        dataset = frozen.profile_sha256 if isinstance(frozen, FrozenFleetRun) else frozen.revision
        if (
            metadata.research_run not in (None, identity)
            or metadata.dataset_sha256 != dataset
            or metadata.scenario_type != request.scenario_type
            or metadata.region != request.region
            or metadata.steps != request.steps
            or result.request != request
        ):
            raise RuntimeError("结果身份核对失败，结果与本次任务的冻结输入不一致。")
        return True

    def result_revision(self, job_id: str, recorded_digest: str | None) -> dict[str, str]:
        try:
            saved = self.jobs.research_record(job_id)
        except KeyError:
            return {}
        source = cast(str, saved["revision"])
        if recorded_digest != source:
            raise ValueError("结果与已保存的算例输入不一致")
        digest = cast(str, self._public_run(saved)["revision"])
        return {source: digest} if source != digest else {}

    def _public_run(self, saved: dict[str, object]) -> dict[str, object]:
        recipe = ResearchCase.model_validate_json(json.dumps(saved["case"]))
        revision = cast(str, saved["revision"])
        raw = frozen_source(recipe, revision)
        if "curve_sha256" in saved and list(cast(Iterable[str], saved["curve_sha256"])) != [
            sha256(curve.csv.encode()).hexdigest() for curve in recipe.curves
        ]:
            raise ValueError("冻结曲线与保存的 CSV 摘要不一致")
        public = self._public_case(recipe)
        if public != recipe:
            digest, raw = freeze(public)
            if not (self.directory / f"{digest}.json").is_file():
                self._save(digest, raw)
        else:
            digest = revision
        experiment = Experiment.model_validate(saved.get("experiment", {}))
        case_id = cast(str | None, saved.get("case_id"))
        normalized = cast(
            dict[str, JsonValue], {**saved, "experiment": experiment.model_dump(mode="json")}
        )
        return {
            **public_record(normalized),
            "case_id": case_id if case_id and len(case_id) == 32 else digest,
            "revision": digest,
            "case_source_json": raw.decode("utf-8"),
            "curve_sha256": [sha256(c.csv.encode()).hexdigest() for c in public.curves],
        }

    def history(self, *, local_editor: bool = False) -> list[dict[str, object]]:
        return [
            s.model_dump(mode="json") for s in self.jobs.research_runs(local_editor=local_editor)
        ]
