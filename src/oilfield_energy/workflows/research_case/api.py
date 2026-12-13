"""Decode declared interval-average forecasts onto the planning time grid."""

import csv
import io
import json
from collections.abc import Iterator
from hashlib import sha256
from math import isfinite
from typing import TypedDict, cast

from pydantic import JsonValue

from .contracts import (
    ClusterSelection,
    CurveFile,
    HistoricalMemberSnapshot,
    MemberSnapshot,
    ResearchCase,
    TariffCurve,
)
from .energy_events import editor_energy_events as editor_energy_events
from .energy_events import profile_energy_events as profile_energy_events
from .operation import RegionalOperation as RegionalOperation
from .operation import simulate_local_regions as simulate_local_regions


class _CurveRegion(TypedDict):
    region: str


def _network_numbers(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {key: _network_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_network_numbers(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def freeze(
    case: ResearchCase, *, legacy_network_numbers: bool = False
) -> tuple[str, bytes]:
    document = case.model_dump(mode="json")
    if not case.members:
        document.pop("members", None)
    else:
        # Compact version selections and portable files share one regional ordering.
        order = {member.region: index for index, member in enumerate(case.members)}
        curves = cast(list[_CurveRegion], document["curves"])
        curves.sort(key=lambda curve: order[curve["region"]])
    if not legacy_network_numbers:
        # StudySpec's open network mapping preserves 10 vs 10.0; browsers do not.
        for region in document["regions"]:
            region["network"] = _network_numbers(region["network"])
    if not case.disabled_resources:
        document.pop("disabled_resources", None)
    raw = json.dumps(
        document,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return sha256(raw).hexdigest(), raw


def frozen_source(case: ResearchCase, revision: str) -> bytes:
    for legacy in (False, True):
        digest, raw = freeze(case, legacy_network_numbers=legacy)
        if digest == revision:
            return raw
    raise ValueError("冻结算例摘要与任务输入不一致")


def compose_case_from_versions(
    selection: ClusterSelection, sources: list[ResearchCase]
) -> ResearchCase:
    members: list[MemberSnapshot] = []
    for revision, source in zip(selection.revisions, sources, strict=True):
        if source.members or len(source.regions) != 1:
            raise ValueError("成员必须是已保存的单微网算例")
        area = source.regions[0]
        pin = MemberSnapshot(
            region=area.region_id,
            title=source.title,
            revision=revision,
            region_name=getattr(area, "region_name", area.region_id),
            cluster_import_limit_mw=source.cluster_import_limit_mw,
            template_sha256=source.template_sha256,
            disabled_resources=source.disabled_resources,
            tariff=source.tariff,
        )
        if freeze(source)[0] != revision:
            pin = HistoricalMemberSnapshot(
                **pin.model_dump(),
                legacy_source_json=frozen_source(source, revision).decode("utf-8"),
            )
        members.append(pin)
    return ResearchCase(
        version="research-cluster-v1",
        title=selection.title,
        cluster_import_limit_mw=selection.cluster_import_limit_mw,
        members=tuple(members),
        regions=tuple(s.regions[0] for s in sources),
        curves=tuple(c for s in sources for c in s.curves),
        tariff=selection.tariff,
    )


def member_cases(cluster: ResearchCase) -> Iterator[ResearchCase]:
    """Rehydrate each original input, including local IDs and curve ordering."""
    curves_by_region: dict[str, list[CurveFile]] = {}
    for curve in cluster.curves:
        curves_by_region.setdefault(curve.region, []).append(curve)
    for pin, area in zip(cluster.members, cluster.regions, strict=True):
        if pin.region_name != getattr(area, "region_name", area.region_id):
            raise ValueError(f"{pin.region} 名称与单微网输入不一致")
        source = ResearchCase(
            version="research-case-custom-v1"
            if area.schema_version == "custom-simulation-v2"
            else "research-case-v1",
            title=pin.title,
            template_sha256=pin.template_sha256,
            cluster_import_limit_mw=pin.cluster_import_limit_mw,
            regions=(area,),
            disabled_resources=pin.disabled_resources,
            curves=tuple(curves_by_region.get(pin.region, ())),
            tariff=pin.tariff,
        )
        try:
            if isinstance(pin, HistoricalMemberSnapshot):
                archived = ResearchCase.model_validate_json(pin.legacy_source_json)
                if (
                    sha256(pin.legacy_source_json.encode()).hexdigest() != pin.revision
                    or freeze(archived)[0] != freeze(source)[0]
                ):
                    raise ValueError("历史原文与成员输入不一致")
                source = archived
            frozen_source(source, pin.revision)
        except ValueError as exc:
            raise ValueError(
                f"{pin.region} 的输入与所选单微网算例 {pin.revision} 不符"
            ) from exc
        yield source


def _interval_samples(
    filename: str, raw: str, step: int, periods: int
) -> Iterator[tuple[float, str, str]]:
    reader = csv.reader(io.StringIO(raw.lstrip("\ufeff")), strict=True)
    duration = periods * 15
    if duration % step:
        raise ValueError(f"{filename}: 文件步长不能完整覆盖 {duration} 分钟")
    expected = 0
    try:
        if next(reader, None) != ["minute", "value"]:
            raise ValueError(f"{filename}: 第 1 行应为 minute,value")
        for row in reader:
            line = f"{filename} 第 {reader.line_num} 行"
            if len(row) != 2:
                raise ValueError(f"{line}: 需要 minute 和 value 两列")
            if row[0].strip() != str(expected) or expected >= duration:
                raise ValueError(
                    f"{line} minute: 应为从 0 开始连续的区间起点，预期 {expected}"
                )
            try:
                value = float(row[1])
            except ValueError as exc:
                raise ValueError(f"{line} value: 无效数值") from exc
            yield value, line, row[1]
            expected += step
    except csv.Error as exc:
        raise ValueError(f"{filename} 第 {reader.line_num} 行: {exc}") from exc
    if expected != duration:
        raise ValueError(f"{filename}: 需要覆盖 [0,{duration}) 分钟")


def tariff_values(source: TariffCurve, periods: int) -> tuple[float, ...]:
    """Validate a complete 15-minute purchase tariff in CNY/MWh."""
    prices: list[float] = []
    for value, line, _ in _interval_samples(
        source.filename, source.csv, source.step_minutes, periods
    ):
        if not isfinite(value) or value < 0:
            raise ValueError(f"{line} value: 电价必须是有限的非负数（元/MWh）")
        prices.append(value)
    return tuple(prices)


def forecast_values(
    source: CurveFile, periods: int, *, maximum_mw: float | None = None
) -> tuple[float, ...]:
    reactive = source.quantity == "load_q"
    units = ("Mvar", "kvar") if reactive else ("MW", "kW")
    if source.unit not in units:
        raise ValueError(
            f"{source.filename}: 单位 {source.unit} 与 {source.quantity} 不匹配"
        )
    samples: list[float] = []
    for value, line, raw_value in _interval_samples(
        source.filename, source.csv, source.step_minutes, periods
    ):
        if not isfinite(value) or (not reactive and value < 0):
            raise ValueError(f"{line} value: 非法功率 {raw_value}")
        converted = value / 1000 if source.unit.startswith("k") else value
        if maximum_mw is not None and converted > maximum_mw:
            raise ValueError(f"{line} value: 可用功率超过 {source.target} 额定容量")
        samples.append(converted)
    duration = periods * 15
    averages = tuple(
        sum(samples[m // source.step_minutes] for m in range(t, t + 15)) / 15
        for t in range(0, duration, 15)
    )
    if not all(isfinite(value) for value in averages):
        raise ValueError(f"{source.filename}: 区间平均功率超出数值范围")
    return averages
