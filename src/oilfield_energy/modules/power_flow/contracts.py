"""Immutable, explicitly scoped synchronous PCC import assessment values."""

from dataclasses import dataclass
from math import hypot, isfinite
from typing import Literal

from .contracts_envelope import ACPowerEnclosure as ACPowerEnclosure
from .contracts_execution_network import (
    EXECUTION_CHECKS as EXECUTION_CHECKS,
    ExecutionNetworkAssessment as ExecutionNetworkAssessment,
    ExecutionNetworkCheck as ExecutionNetworkCheck,
    ExecutionNetworkFinding as ExecutionNetworkFinding,
    ExecutionNetworkStop as ExecutionNetworkStop,
)
from .contracts_envelope import (
    ACPointObservation as ACPointObservation,
    ACBoxCertificate as ACBoxCertificate, EnvelopeBranch as EnvelopeBranch,
    PowerInterval as PowerInterval, RadialEnvelope as RadialEnvelope,
)

AssessmentStatus = Literal["passed", "violated", "unknown", "not_computed"]
ClusterStage = Literal["centralized_reference", "admm_reference", "day_ahead", "intraday", "minute"]


class PowerFactorEnvelopeFailure(ValueError):
    """The only failed AC check was the PCC power-factor envelope."""

    def __init__(
        self, reason: str, region: str | None, minute: int, minimum: float,
        p: PowerInterval, q: PowerInterval,
    ) -> None:
        self.region = region
        self.minute = minute
        self.minimum = minimum
        self.p, self.q = p, q
        self.p_low = p.low
        self.q_abs = max(abs(q.low), abs(q.high))
        apparent = hypot(self.p_low, self.q_abs)
        self.pf_bound = self.p_low / apparent if apparent else 0.0
        super().__init__(
            f"{reason}（{region or '集群整体'}，第 {minute} 分钟，功率因数校核下界 "
            f"{self.pf_bound:.17g}，要求 {minimum}，有功下界 {p.low:.12g} MW，"
            f"无功绝对值上界 {self.q_abs:.12g} Mvar）"
        )


class NetworkEnvelopeFailure(ValueError):
    """Regional network or aggregate import evidence rejected at one minute."""

    def __init__(
        self, reason: str, region: str | None, minute: int,
        certificate: ACBoxCertificate | None = None, p: PowerInterval | None = None,
    ) -> None:
        super().__init__(f"{reason}（{region or '集群整体'}，第 {minute} 分钟）")
        self.region = region
        self.minute = minute
        self.certificate = certificate
        self.p = p


@dataclass(frozen=True)
class FlowNumerics:
    """Independent step, equation-residual and singularity tolerances (pu)."""

    voltage_step_tolerance_pu: float = 1e-10
    power_balance_tolerance_pu: float = 1e-8
    singular_voltage_pu: float = 1e-8

    def __post_init__(self) -> None:
        for value in (
            self.voltage_step_tolerance_pu,
            self.power_balance_tolerance_pu,
            self.singular_voltage_pu,
        ):
            if isinstance(value, bool) or not isfinite(value) or value <= 0:
                raise ValueError("flow numerical tolerances must be finite and positive")


@dataclass(frozen=True)
class RadialBalanceBranch:
    """Indices refer to one common bus axis; impedance is on the child side."""

    parent_index: int
    child_index: int
    impedance_pu: complex
    tap_ratio: float


@dataclass(frozen=True)
class PowerBalanceResidual:
    maximum_p_pu: float
    maximum_q_pu: float

    @property
    def maximum_pu(self) -> float:
        return max(self.maximum_p_pu, self.maximum_q_pu)


@dataclass(frozen=True)
class PointInputValidation:
    point_id: str
    source: str
    reasons: tuple[str, ...]

    @property
    def valid(self) -> bool:
        return not self.reasons


class SingularPowerVoltage(FloatingPointError):
    """A nonzero constant-power demand cannot be evaluated at this voltage."""


@dataclass(frozen=True)
class RegionalImport:
    """Positive import in MW, elapsed minutes on a shared simulation origin.

    Tuple inputs own values. `valid` describes physical/measurement validity,
    not whether a known operating point violates an engineering constraint.
    """

    name: str
    time_minutes: tuple[float, ...]
    import_mw: tuple[float, ...]
    valid: tuple[bool, ...]


@dataclass(frozen=True)
class ClusterImportAssessment:
    stage: ClusterStage
    status: AssessmentStatus
    limit_mw: float
    tolerance_mw: float
    peak_import_mw: float | None
    violation_steps: int | None
    sample_count: int
    reason: str


@dataclass(frozen=True)
class ClusterValidation:
    """A reference-only pass never certifies uncomputed execution stages."""

    scope: Literal["reference_only", "hierarchical_execution"]
    assessed_scope_status: AssessmentStatus
    execution_status: AssessmentStatus
    stages: tuple[ClusterImportAssessment, ...]
    version: Literal["cluster-validation-v1"] = "cluster-validation-v1"


@dataclass(frozen=True)
class ClusterPowerFactorPolicy:
    """Per-slot positive-import plan target, not a contractual time average."""

    target: float
    numerical_tolerance: float = 1e-9  # Dimensionless PF comparison tolerance.
    version: Literal["cluster-plan-power-factor-v1"] = "cluster-plan-power-factor-v1"

    def __post_init__(self) -> None:
        if isinstance(self.target, bool) or not isfinite(self.target) or not 0 < self.target <= 1:
            raise ValueError("power factor target must be in (0, 1]")
        if (
            isinstance(self.numerical_tolerance, bool)
            or not isfinite(self.numerical_tolerance)
            or not 0 <= self.numerical_tolerance < self.target
            or self.version != "cluster-plan-power-factor-v1"
        ):
            raise ValueError("invalid power factor numerical policy")


@dataclass(frozen=True)
class RegionalPCCPower:
    name: str
    time_minutes: tuple[float, ...]
    p_mw: tuple[float, ...]
    q_mvar: tuple[float, ...]  # Signed PCC import; sum before taking magnitude.
    valid: tuple[bool, ...]


@dataclass(frozen=True)
class ClusterPowerFactorPoint:
    time_minutes: float
    p_mw: float
    q_mvar: float
    power_factor: float | None
    status: AssessmentStatus
    reason: str


@dataclass(frozen=True)
class ClusterPowerFactorAssessment:
    stage: ClusterStage
    policy: ClusterPowerFactorPolicy
    status: AssessmentStatus
    points: tuple[ClusterPowerFactorPoint, ...]
    reason: str
