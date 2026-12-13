"""Versioned input for offline project experiments."""

from typing import Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, model_validator

from oilfield_energy.modules.studies.contracts import (
    PACKAGED_REGIONS,
    RegionalStudySpec,
    RegionId,
    StudySpec,
)

from .contracts_energy_events import StorageEnergyEvent as StorageEnergyEvent
from .contracts_fleet import SingleFleetProfile as SingleFleetProfile
from .contracts_inventory import NetworkCaseEntry as NetworkCaseEntry
from .contracts_inventory import NetworkResearchCase as NetworkResearchCase
from .contracts_inventory import OpenedResearchCase as OpenedResearchCase
from .contracts_local_pv import LocalOperatingRules as LocalOperatingRules
from .contracts_operating import OperatingEvidence as OperatingEvidence

Quantity = Literal["load_p", "load_q", "wind_available", "pv_available"]


class ResearchQueueFull(RuntimeError):
    """The existing queue has no admission capacity."""


class ResearchStorageFull(RuntimeError):
    """The existing job store has no admission capacity."""


class ResearchCaseConflict(RuntimeError):
    """The saved input changed after the editor opened it."""


class ResourceLocation(BaseModel):
    id: str
    bus: str
    kind: str


class RegionInspection(BaseModel):
    region: str
    period: int
    buses: list[str]
    branches: list[str]
    resources: list[ResourceLocation]
    series: dict[str, dict[str, list[float]]]
    converged: bool
    reason: str
    pcc_p_mw: float | None
    pcc_q_mvar: float | None
    loss_mw: float | None
    voltage_pu: dict[str, float]
    loading_pu: dict[str, float]


class Inspection(BaseModel):
    revision: str
    regions: list[RegionInspection]
    steps: int


class CurveFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    filename: str = Field(min_length=1, max_length=160)
    region: RegionId
    # Loads use bus IDs; renewable availability uses stable resource IDs.
    target: str = Field(min_length=1, max_length=160)
    quantity: Quantity
    unit: Literal["MW", "kW", "Mvar", "kvar"]
    step_minutes: Literal[1, 5, 15, 30, 60] = 15
    csv: str = Field(min_length=1, max_length=120_000)


class TariffCurve(BaseModel):
    """One wholesale purchase price per 15-minute interval of an entire case."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    filename: str = Field(min_length=1, max_length=160)
    unit: Literal["CNY/MWh"] = "CNY/MWh"
    step_minutes: Literal[15] = 15
    csv: str = Field(min_length=1, max_length=120_000)


class TariffPreview(BaseModel):
    price_cny_per_mwh: tuple[float, ...]


class CustomStudySpec(RegionalStudySpec, frozen=True):
    """A user-authored synthetic grid using the existing study model."""

    schema_version: Literal["custom-simulation-v2"]
    region_name: str = Field(min_length=1, max_length=80)


def _region_kind(value: object) -> str:
    version = (
        cast(dict[object, object], value).get("schema_version")
        if isinstance(value, dict)
        else getattr(value, "schema_version", None)
    )
    return "custom" if version == "custom-simulation-v2" else "template"


ResearchRegion = Annotated[
    Annotated[CustomStudySpec, Tag("custom")] | Annotated[StudySpec, Tag("template")],
    Discriminator(_region_kind),
]

Revision = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]


class FrozenRegionVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    region: RegionId
    title: str = Field(min_length=1, max_length=100)
    revision: Revision
    region_name: str


class MemberSnapshot(FrozenRegionVersion):
    """Original single-case fields needed to reproduce the member's digest."""

    cluster_import_limit_mw: float = Field(gt=0, allow_inf_nan=False)
    template_sha256: Revision | None = None
    disabled_resources: tuple[str, ...] = ()
    tariff: TariffCurve | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class HistoricalMemberSnapshot(MemberSnapshot):
    """Retain original bytes when a browser cannot represent their numeric spelling."""

    legacy_source_json: str


class ClusterSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revisions: tuple[Revision, ...] = Field(min_length=2)
    title: str = Field(min_length=1, max_length=100)
    cluster_import_limit_mw: float = Field(gt=0, allow_inf_nan=False)
    tariff: TariffCurve | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def distinct_versions(self) -> "ClusterSelection":
        if len(set(self.revisions)) != len(self.revisions):
            raise ValueError("同一单微网算例不能重复加入集群")
        return self


class ClusterCaseSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_ids: tuple[Annotated[str, Field(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")], ...] = Field(min_length=2)
    title: str = Field(min_length=1, max_length=100)
    cluster_import_limit_mw: float = Field(gt=0, allow_inf_nan=False)


class RegionCatalog(BaseModel):
    versions: list[FrozenRegionVersion]


class FrozenCaseVersion(BaseModel):
    revision: Revision
    title: str
    regions: tuple[RegionId, ...]
    start: str
    intervals: int
    interval_minutes: int


class CaseCatalog(BaseModel):
    versions: list[FrozenCaseVersion]


class SavedCase(BaseModel):
    case_id: str
    title: str
    input_sha256: Revision
    regions: tuple[RegionId, ...]
    region_name: str
    start: str
    intervals: int
    interval_minutes: int
    fixed_profile: bool = Field(default=False, exclude_if=lambda value: not value)
    operating_rules: Literal["local-pv-v1"] | None = Field(default=None, exclude_if=lambda value: value is None)


class SavedCases(BaseModel):
    cases: list[SavedCase]


class EditorCaseCatalog(BaseModel):
    cases: list[SavedCase | NetworkCaseEntry]


class CaseName(BaseModel):
    title: str


class ResearchCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    version: Literal[
        "research-case-v1", "research-case-custom-v1", "research-cluster-v1"
    ]
    title: str = Field(min_length=1, max_length=100)
    template_sha256: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    regions: tuple[ResearchRegion, ...] = Field(min_length=1)
    members: tuple[HistoricalMemberSnapshot | MemberSnapshot, ...] = ()
    cluster_import_limit_mw: float = Field(gt=0)
    curves: tuple[CurveFile, ...] = ()
    disabled_resources: tuple[str, ...] = Field(default=(), max_length=288)
    tariff: TariffCurve | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def compatible_regions(self) -> "ResearchCase":
        if self.version == "research-cluster-v1":
            if self.template_sha256 is not None or self.disabled_resources:
                raise ValueError("组合集群的模板来源和停运设备须按成员保存")
            regions = [r.region_id for r in self.regions]
            if len(set(regions)) != len(regions) or len(regions) < 2:
                raise ValueError(
                    "组合集群至少需要两个不同区域，同一区域只能选择一个算例"
                )
            if [m.region for m in self.members] != regions:
                raise ValueError("成员算例清单与区域列表不一致")
            names = set(regions)
            if any(c.region not in names for c in self.curves):
                raise ValueError("曲线引用了集群以外的区域")
            first = self.regions[0]
            for other in self.regions[1:]:
                for key in ("start", "intervals", "interval_minutes", "pf_min"):
                    left, right = getattr(first, key), getattr(other, key)
                    if key == "start":
                        left, right = left.isoformat(), right.isoformat()
                    if left != right:
                        raise ValueError(
                            f"{first.region_id} 与 {other.region_id} 的 {key} 不一致（{left} / {right}）"
                        )
            # Each embedded single case is revalidated and hash-verified before use.
            return self
        if self.members or len(self.regions) > 3 or len(self.curves) > 192:
            raise ValueError("单微网或预置模板算例的成员、区域数量或曲线数量无效")
        custom = [r for r in self.regions if isinstance(r, CustomStudySpec)]
        if self.version == "research-case-custom-v1":
            if (
                len(self.regions) != 1
                or len(custom) != 1
                or self.template_sha256 is not None
            ):
                raise ValueError("自建算例需要一个独立区域，不能声明项目模板来源")
            if custom[0].region_id in PACKAGED_REGIONS:
                raise ValueError("自建区域编号与项目预置区域重复")
        elif custom or self.template_sha256 is None:
            raise ValueError("模板算例需要项目预置区域和模板来源摘要")
        names = {r.region_id for r in self.regions}
        if len(names) != len(self.regions):
            raise ValueError("区域标识重复")
        axes = {
            (r.start.isoformat(), r.intervals, r.interval_minutes, r.pf_min)
            for r in self.regions
        }
        if len(axes) != 1:
            raise ValueError("各区域的起点、时长、步长和功率因数判据必须一致")
        ids = [d.resource_id for r in self.regions for d in r.resources]
        if len(set(ids)) != len(ids):
            raise ValueError("跨区域设备标识重复")
        branch_ids: list[str] = []
        for r in self.regions:
            branches = r.network.get("branches")
            if not isinstance(branches, list) or len(branches) > 256:
                raise ValueError(
                    f"{r.region_id}.network.branches 需要最多 256 条支路的列表"
                )
            for branch in branches:
                if not isinstance(branch, dict) or not isinstance(
                    branch_id := branch.get("branch_id"), str
                ):
                    raise ValueError(f"{r.region_id}.network.branches 缺少支路标识")
                branch_ids.append(branch_id)
        for key, values in (
            ("母线", [b for r in self.regions for b in r.bus_ids]),
            ("支路", branch_ids),
        ):
            if len(set(values)) != len(values):
                raise ValueError(f"回放要求各区域{key}标识唯一")
        if len(set(self.disabled_resources)) != len(self.disabled_resources) or set(
            self.disabled_resources
        ) - set(ids):
            raise ValueError("停运清单含有重复或已删除的设备")
        for r in self.regions:
            if len(r.bus_ids) > 64 or len(r.resources) > 96:
                raise ValueError(
                    f"{r.region_id} 超出研发预检限额（64 母线、96 个资源）"
                )
            if not r.loads:
                raise ValueError(f"{r.region_id} 至少需要一个负荷")
            if (
                r.start.hour * 60 + r.start.minute + 15 * r.intervals > 1440
                or r.start.second
                or r.start.microsecond
            ):
                raise ValueError(
                    f"{r.region_id} 需要整分钟起点及同一仿真日内的完整区间"
                )
            for d in r.resources:
                if (d.kind in ("storage", "pv") and d.q_max_mvar != 0) or (
                    d.kind == "svg" and d.p_max_mw != 0
                ):
                    raise ValueError(
                        f"{d.resource_id}: 当前模型的光伏及储能无功、SVG 有功额定值须为 0"
                    )
                if d.kind in ("wind", "pv", "storage") and d.p_max_mw <= 0:
                    raise ValueError(
                        f"{d.resource_id}: 有功额定容量必须为正，停运请使用设备投运状态"
                    )
                if (
                    not d.resource_id.strip()
                    or max(d.p_max_mw, d.q_max_mvar) > d.s_max_mva
                ):
                    raise ValueError(f"{d.resource_id}: 设备标识或 P/Q/S 额定值无效")
        keys = [(c.region, c.target, c.quantity) for c in self.curves]
        if len(keys) != len(set(keys)):
            raise ValueError("同一对象和物理量重复绑定曲线")
        if any(c.region not in names for c in self.curves):
            raise ValueError("曲线引用了算例以外的区域")
        return self
