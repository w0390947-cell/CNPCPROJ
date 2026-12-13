# pyright: strict
"""Predeclared E6 network scans, retaining unsuccessful and unknown samples."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from oilfield_energy.modules.resources.contracts import ResourceKind, TubeCommand


class Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class NetworkBoundaryScan(Value):
    version: Literal["network-boundary-scan-v1"] = "network-boundary-scan-v1"
    branch_rating_factors: tuple[float, ...] = (0.8, 1.0, 1.2)
    cluster_import_factors: tuple[float, ...] = (0.8, 1.0, 1.2)
    power_factors: tuple[float, ...] = (0.9, 0.95, 0.99)
    # One signed fraction per region, applied to its resource Q bounds.
    reactive_patterns: tuple[tuple[float, ...], ...]
    # Other channels retain the supplied base command (e.g. SVG compensation).
    reactive_resource_kinds: tuple[ResourceKind, ...] = ("wind", "pv", "storage", "svg")
    commands: tuple[tuple[TubeCommand, ...], ...]
    max_cases: int = Field(default=4096, ge=1, le=65536)

    @model_validator(mode="after")
    def grids(self) -> "NetworkBoundaryScan":
        if not self.reactive_resource_kinds or len(
            set(self.reactive_resource_kinds)
        ) != len(self.reactive_resource_kinds):
            raise ValueError("reactive resource kinds must be nonempty and unique")
        for values in (
            self.branch_rating_factors,
            self.cluster_import_factors,
            self.power_factors,
        ):
            if (
                not values
                or len(set(values)) != len(values)
                or any(x <= 0 for x in values)
            ):
                raise ValueError("scan axes must be nonempty, positive and unique")
        if any(x > 1 for x in self.power_factors):
            raise ValueError("power factors exceed one")
        if (
            not self.reactive_patterns
            or not self.commands
            or len(set(self.reactive_patterns)) != len(self.reactive_patterns)
            or len(set(self.commands)) != len(self.commands)
        ):
            raise ValueError("reactive/command axes must be nonempty and unique")
        if any(
            not pattern or any(abs(x) > 1 for x in pattern)
            for pattern in self.reactive_patterns
        ):
            raise ValueError("reactive fractions must lie in [-1,1]")
        count = (
            len(self.branch_rating_factors)
            * len(self.cluster_import_factors)
            * len(self.power_factors)
            * len(self.reactive_patterns)
            * len(self.commands)
        )
        if count > self.max_cases:
            raise ValueError("predeclared scan exceeds its explicit case cap")
        return self


class BoundaryMargins(Value):
    second: int
    voltage_pu: float | None
    branch_mva: float | None
    regional_pcc_mw: float | None
    regional_pf_mw: float | None
    cluster_import_mw: float | None
    cluster_pf_mw: float | None
    energy_mwh: float
    ac_unknown: bool


class BoundaryScanCase(Value):
    case_id: int
    branch_rating_factor: float
    cluster_import_factor: float
    power_factor: float
    reactive_pattern: tuple[float, ...]
    command_index: int
    executed_commands: tuple[TubeCommand, ...]
    full_check: Literal["passed", "unknown"]
    endpoint_check: Literal["passed", "unknown"]
    full_reason: str
    endpoint_reason: str
    observations: tuple[BoundaryMargins, ...]
    initial_network_violated: bool
    endpoints_network_violated: bool
    interior_network_violated: bool
    endpoint_accepted_interior_counterexample: bool


class NetworkBoundaryResult(Value):
    version: Literal["network-boundary-result-v1"] = "network-boundary-result-v1"
    input_sha256: str
    frame_sha256: str
    scan: NetworkBoundaryScan
    cases: tuple[BoundaryScanCase, ...]
    sampled_counterexamples: int
    unknown_ac_cases: int
    sample_seconds: Literal[1] = 1
    safety_certified: Literal[False] = False
