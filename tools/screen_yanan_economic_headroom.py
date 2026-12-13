"""Estimate optimistic economic headroom on a frozen Yan'an comparison batch.

This offline diagnostic deliberately relaxes the physical dispatch model. Its
results are research evidence about where to spend simulation time.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Protocol, TypedDict, cast

import numpy as np

# The installed SciPy does not publish the solver result and sparse matrix types.
import scipy  # pyright: ignore[reportMissingTypeStubs]
from numpy.typing import NDArray
from scipy import optimize  # pyright: ignore[reportMissingTypeStubs]
from scipy.sparse import lil_matrix  # pyright: ignore[reportMissingTypeStubs]

from oilfield_energy.modules.dispatch.contracts import SlotStorageSchedule as SlotStorageSchedule
from oilfield_energy.workflows.research_case.contracts import SingleFleetProfile

SOLVER_TOLERANCE = 1e-8


class _EncodedRows(Protocol):
    @property
    def indptr(self) -> NDArray[np.signedinteger]: ...

    @property
    def indices(self) -> NDArray[np.signedinteger]: ...

    @property
    def data(self) -> NDArray[np.float64]: ...


class _EqualityResult(Protocol):
    @property
    def marginals(self) -> NDArray[np.float64]: ...


class _LinearResult(Protocol):
    @property
    def x(self) -> NDArray[np.float64] | None: ...

    @property
    def success(self) -> bool: ...

    @property
    def fun(self) -> float: ...

    @property
    def message(self) -> str: ...

    @property
    def eqlin(self) -> _EqualityResult: ...


class _Linprog(Protocol):
    def __call__(
        self,
        objective: NDArray[np.float64],
        *,
        A_eq: object,
        b_eq: NDArray[np.float64],
        A_ub: object | None = None,
        b_ub: NDArray[np.float64] | None = None,
        bounds: list[tuple[float, float]],
        method: str,
        options: dict[str, float],
    ) -> _LinearResult: ...


class _RegionalHeadroom(TypedDict):
    region: str
    frozen_sha256: str
    baseline_result_sha256: str
    profile_sha256: str
    comparison_input_sha256: str
    baseline_purchased_mwh: float
    baseline_total_cost_cny: float
    favorable_envelope: dict[str, float]
    curve_interpolation: str
    baseline_terminal_mwh_by_device: dict[str, float]
    inventory_cases: dict[str, dict[str, float]]


def slot_means(values: np.ndarray, next_weight: float) -> np.ndarray:
    """Average the samples in each interval, taking the last value as constant."""
    following = np.append(values[1:], values[-1])
    return (1 - next_weight) * values + next_weight * following


def evaluate_dual_bound(
    coefficients: object,
    target: np.ndarray,
    objective: np.ndarray,
    bounds: list[tuple[float, float]],
    multipliers: np.ndarray,
) -> Fraction:
    """Evaluate the Lagrangian bound exactly on the LP's encoded coefficients."""
    sparse_rows = cast(_EncodedRows, coefficients)
    residual = [Fraction(float(value)) for value in objective]
    value = Fraction()
    for row, raw_multiplier in enumerate(multipliers):
        multiplier = Fraction(float(raw_multiplier))
        value += Fraction(float(target[row])) * multiplier
        for index in range(sparse_rows.indptr[row], sparse_rows.indptr[row + 1]):
            col = sparse_rows.indices[index]
            residual[col] -= Fraction(float(sparse_rows.data[index])) * multiplier
    for reduced_cost, (lower, upper) in zip(residual, bounds, strict=True):
        value += reduced_cost * Fraction(float(lower if reduced_cost >= 0 else upper))
    return value


def solve_relaxation(
    profile: SingleFleetProfile,
    *,
    load_fraction: float,
    renewable_fraction: float,
    sample_seconds: int,
    terminal_mwh: dict[str, float] | None,
    minimize_cost: bool,
    relax_storage_sampling: bool = False,
) -> float:
    """Use slot-average MW, MWh energy states and the frozen tariff.

    A copper-plate balance drops all network loss, P/Q capacity coupling,
    ramping and security restrictions. Storage keeps independent ratings and
    efficiency. A conservative study option allows differences between
    left-hand sampling and integration of the minute-linear storage path.
    """
    slot_seconds = profile.step_minutes * 60
    if sample_seconds <= 0 or slot_seconds % sample_seconds:
        raise ValueError("sample spacing must divide the planning interval")
    if not 0 <= load_fraction < 1 or not math.isfinite(renewable_fraction) or renewable_fraction < 0:
        raise ValueError("invalid favorable disturbance envelope")
    next_weight = (slot_seconds - sample_seconds) / (2 * slot_seconds)
    if profile.curve_interpolation == "hold":
        next_weight = 0.0

    # Aggregation uses the single frozen profile's common slot order.
    load_by_bus = np.asarray(profile.p_load_mw, dtype=np.float64)
    load = slot_means((1 - load_fraction) * load_by_bus.sum(axis=1), next_weight)
    renewable = sum(
        (np.asarray(device.available_mw, dtype=np.float64) for device in (*profile.wind, *profile.pv)),
        start=np.zeros(len(load), dtype=np.float64),
    )
    renewable = slot_means((1 + renewable_fraction) * renewable, next_weight)
    return solve_slot_relaxation(
        profile, load, renewable, sample_seconds=sample_seconds, terminal_mwh=terminal_mwh,
        minimize_cost=minimize_cost, relax_storage_sampling=relax_storage_sampling,
    )


def solve_slot_relaxation(
    profile: SingleFleetProfile,
    load_mw: np.ndarray,
    renewable_mw: np.ndarray,
    *,
    sample_seconds: int,
    terminal_mwh: dict[str, float] | None,
    minimize_cost: bool,
    relax_storage_sampling: bool,
    record_storage: Callable[[dict[str, SlotStorageSchedule]], None] | None = None,
    candidate_movement_purchase_allowance_mwh: float | None = None,
    slot_minutes: int | None = None,
) -> float:
    """Bound the slot model and optionally record its relaxed storage trajectory."""
    minutes = profile.step_minutes if slot_minutes is None else slot_minutes
    if minutes <= 0 or profile.step_minutes % minutes:
        raise ValueError("optimization slots must divide the frozen profile interval")
    slots_per_period = profile.step_minutes // minutes
    slots = profile.periods * slots_per_period
    if (
        load_mw.shape != (slots,) or renewable_mw.shape != (slots,)
        or not np.isfinite(load_mw).all() or not np.isfinite(renewable_mw).all()
        or (renewable_mw < 0).any()
    ):
        raise ValueError("load and available renewable power must have the frozen slot axis")
    load = load_mw.copy()
    renewable = renewable_mw
    slot_seconds = minutes * 60
    if sample_seconds <= 0 or slot_seconds % sample_seconds:
        raise ValueError("sample spacing must divide the planning interval")
    hours = minutes / 60

    devices = profile.storage
    storage_rating_mw = math.fsum(d.power_mw for d in devices)
    if candidate_movement_purchase_allowance_mwh is not None and (
        minimize_cost
        or relax_storage_sampling
        or record_storage is None
        or not 0 <= candidate_movement_purchase_allowance_mwh < math.inf
    ):
        raise ValueError("storage smoothing requires a physical purchase candidate and finite allowance")
    throughput_allowance_cny = 0.0
    if relax_storage_sampling and devices:
        if 60 % sample_seconds:
            raise ValueError("storage sampling allowance requires a whole-minute sample grid")
        # Under linear interpolation the left-rule errors for signed power
        # telescope. The slot's endpoint range is bounded by twice the rating.
        load -= sample_seconds * storage_rating_mw / slot_seconds
        # For absolute power, use total variation instead. Each minute varies
        # by at most twice the rating, including when crossing zero.
        throughput_allowance_cny = (
            sample_seconds * storage_rating_mw * minutes * len(load)
            / 3600 * profile.storage_throughput_cny_per_mwh
        )
    if terminal_mwh is not None and (
        terminal_mwh.keys() != {d.id for d in devices} or any(
            not d.minimum_mwh <= terminal_mwh[d.id] <= d.capacity_mwh for d in devices
        )
    ):
        raise ValueError("terminal inventory must match the available storage devices and energy bounds")
    width = 3 + 3 * len(devices)
    rows = 1 + len(devices)
    equality = lil_matrix((len(load) * rows, len(load) * width), dtype=np.float64)
    target = np.zeros(len(load) * rows, dtype=np.float64)
    objective = np.zeros(len(load) * width, dtype=np.float64)
    bounds: list[tuple[float, float]] = []
    for slot, demand in enumerate(load):
        col = slot * width
        row = slot * rows
        # Permit discarding surplus power in the relaxation.
        equality[row, col:col + 3] = (1, 1, -1)
        objective[col] = hours * (profile.purchase_price[slot // slots_per_period] if minimize_cost else 1)
        target[row] = demand
        # Any excess import can be removed together with surplus without
        # increasing either objective. These bounds retain a minimizer and
        # let the dual check price residuals of either sign.
        import_upper = math.nextafter(max(0.0, demand) + storage_rating_mw, math.inf)
        surplus_upper = math.nextafter(
            math.fsum((import_upper, renewable[slot], storage_rating_mw, -demand)), math.inf,
        )
        bounds.extend(((0, import_upper), (0, renewable[slot]), (0, surplus_upper)))
        for index, device in enumerate(devices):
            charge = col + 3 + 3 * index
            discharge = charge + 1
            end_energy = charge + 2
            equality[row, charge:discharge + 1] = (-1, 1)
            state_row = row + 1 + index
            equality[state_row, charge:end_energy + 1] = (
                -hours * device.eta_charge, hours / device.eta_discharge, 1,
            )
            if slot > 0:
                equality[state_row, end_energy - width] = -1
            else:
                target[state_row] = device.initial_mwh
            if minimize_cost:
                objective[charge:discharge + 1] = hours * profile.storage_throughput_cny_per_mwh
            energy_bounds = (device.minimum_mwh, device.capacity_mwh)
            if terminal_mwh is not None and slot == len(load) - 1:
                target_mwh = terminal_mwh[device.id]
                energy_bounds = (target_mwh, target_mwh)
            bounds.extend(((0, device.power_mw), (0, device.power_mw), energy_bounds))

    matrix = equality.tocsr()
    linprog = cast(_Linprog, optimize.linprog)  # pyright: ignore[reportUnknownMemberType]
    options = {
        "primal_feasibility_tolerance": SOLVER_TOLERANCE,
        "dual_feasibility_tolerance": SOLVER_TOLERANCE,
    }
    result = linprog(objective, A_eq=matrix, b_eq=target, bounds=bounds, method="highs", options=options)
    if not result.success or not math.isfinite(result.fun):
        raise ValueError(f"HiGHS did not solve the relaxation: {result.message}")
    bound = evaluate_dual_bound(matrix, target, objective, bounds, result.eqlin.marginals)
    if minimize_cost:
        bound -= Fraction(throughput_allowance_cny)
    if record_storage is not None:
        primal = result.x
        if candidate_movement_purchase_allowance_mwh is not None and devices and len(load) > 1:
            base_width = len(objective)
            movements = (len(load) - 1) * len(devices)
            inequality = lil_matrix((1 + 2 * movements, base_width + movements), dtype=np.float64)
            upper = np.zeros(1 + 2 * movements, dtype=np.float64)
            movement_cost = np.zeros(base_width + movements, dtype=np.float64)
            movement_cost[base_width:] = 1.0
            inequality[0, :base_width] = objective
            upper[0] = result.fun + candidate_movement_purchase_allowance_mwh
            movement_bounds: list[tuple[float, float]] = []
            for slot in range(len(load) - 1):
                for i, device in enumerate(devices):
                    k = slot * len(devices) + i
                    charge = slot * width + 3 + 3 * i
                    movement_cost[charge:charge + 2] = 0.001
                    if slot == len(load) - 2:
                        movement_cost[charge + width:charge + width + 2] = 0.001
                    columns = (charge, charge + 1, charge + width, charge + width + 1)
                    for row, sign in ((2 * k + 1, 1), (2 * k + 2, -1)):
                        inequality[row, list(columns)] = (sign, -sign, -sign, sign)
                        inequality[row, base_width + k] = -1.0
                    movement_bounds.append((0.0, 2 * device.power_mw))
            candidate_equality = lil_matrix((len(target), base_width + movements), dtype=np.float64)
            candidate_equality[:, :base_width] = matrix
            candidate = linprog(
                movement_cost, A_eq=candidate_equality.tocsr(), b_eq=target,
                A_ub=inequality.tocsr(), b_ub=upper, bounds=[*bounds, *movement_bounds],
                method="highs", options=options,
            )
            if not candidate.success or candidate.x is None:
                raise ValueError(f"HiGHS did not smooth the storage candidate: {candidate.message}")
            primal = candidate.x[:base_width]
        if primal is None or primal.size != len(load) * width or not np.all(np.isfinite(primal)):
            raise ValueError("HiGHS did not return a complete finite storage trajectory")
        values = primal.reshape(len(load), width)
        schedules: dict[str, SlotStorageSchedule] = {}
        for i, device in enumerate(devices):
            charge = 3 + 3 * i
            schedules[device.id] = SlotStorageSchedule(
                tuple(map(float, values[:, charge])),
                tuple(map(float, values[:, charge + 1])),
                tuple(map(float, values[:, charge + 2])),
            )
        record_storage(schedules)
    rounded = float(bound)
    return max(0.0, math.nextafter(rounded, -math.inf) if rounded > bound else rounded)


def screen_batch(root: Path) -> dict[str, object]:
    started = time.perf_counter()
    summary_bytes = (root / "summary.json").read_bytes()
    summary = json.loads(summary_bytes)
    rows: list[_RegionalHeadroom] = []
    for record in summary["runs"]:
        region = record["region"]
        region_dir = root / region.lower()
        frozen_bytes = (region_dir / "frozen-input.json").read_bytes()
        frozen = json.loads(frozen_bytes)
        if frozen["case_id"] != record["case_id"] or frozen["revision"] != record["input_sha256"]:
            raise ValueError(f"{region}: frozen input does not match baseline summary")
        profile_bytes = frozen["profile_json"].encode("utf-8")
        if hashlib.sha256(profile_bytes).hexdigest() != frozen["profile_sha256"]:
            raise ValueError(f"{region}: frozen profile digest changed")
        if not all(record[key] for key in ("complete_execution", "complete_metering")):
            raise ValueError(f"{region}: baseline lacks full execution and billing")
        request = frozen["request"]
        if (
            not request["storage_enabled"] or request.get("events")
            or any(frozen["case"].get(key) for key in (
                "execution_events", "storage_energy_events", "device_command_events",
            ))
        ):
            raise ValueError(f"{region}: unsupported custom events or disabled storage")
        profile = SingleFleetProfile.model_validate_json(profile_bytes)
        if (
            len(profile.purchase_price) * profile.step_minutes != summary["requested_minutes_per_region"]
            or request["steps"] != len(profile.purchase_price)
            or request["sample_step_seconds"] != summary["sampling_seconds"]
        ):
            raise ValueError(f"{region}: paired run time grid differs")
        result_bytes = (region_dir / "result.json").read_bytes()
        result = json.loads(result_bytes)
        bill = result["execution_bill"]
        minutes = profile.periods * profile.step_minutes
        history = result["local_operation"]["regions"][region]
        if (
            len(history) != minutes
            or bill["metered_minutes"] != minutes
            or bill["comparison_input_sha256"] != record["comparison_input_sha256"]
            or bill["full_period_purchased_mwh"] != record["pcc_import_mwh"]
            or bill["full_period_cost_cny"] != record["cost_cny"]
        ):
            raise ValueError(f"{region}: archived execution or bill differs from the baseline summary")
        terminal_mwh = history[-1]["storage_mwh"]
        disturbance = request["disturbance"]
        margins = {
            "load_fraction": disturbance["load_fraction"],
            "renewable_fraction": disturbance["renewable_fraction"],
            "sample_seconds": request["sample_step_seconds"],
        }
        inventory_cases = {"matched_baseline": terminal_mwh}
        if profile.storage:
            inventory_cases["unrestricted_terminal"] = None
        metrics = {
            key: {
                "optimistic_purchased_mwh": solve_relaxation(
                    profile, **margins, terminal_mwh=terminal, minimize_cost=False,
                    relax_storage_sampling=True,
                ),
                "optimistic_total_cost_cny": solve_relaxation(
                    profile, **margins, terminal_mwh=terminal, minimize_cost=True,
                    relax_storage_sampling=True,
                ),
            }
            for key, terminal in inventory_cases.items()
        }
        rows.append({
            "region": region,
            "frozen_sha256": hashlib.sha256(frozen_bytes).hexdigest(),
            "baseline_result_sha256": hashlib.sha256(result_bytes).hexdigest(),
            "profile_sha256": frozen["profile_sha256"],
            "comparison_input_sha256": record["comparison_input_sha256"],
            "baseline_purchased_mwh": record["pcc_import_mwh"],
            "baseline_total_cost_cny": record["cost_cny"],
            "favorable_envelope": margins,
            "curve_interpolation": profile.curve_interpolation,
            "baseline_terminal_mwh_by_device": terminal_mwh,
            "inventory_cases": metrics,
        })
    return {
        "report_version": 3,
        "purpose": "optimistic screening; no AC or execution certification",
        "summary_sha256": hashlib.sha256(summary_bytes).hexdigest(),
        "tool_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "solver": "HiGHS through scipy.optimize.linprog",
        "scipy_version": scipy.__version__,
        "lp_feasibility_tolerance": SOLVER_TOLERANCE,
        "lp_bound_evidence": "rational recomputation of the box-constrained Lagrangian on the encoded LP",
        "storage_billing_allowance": "left sample vs minute-linear integration",
        "elapsed_seconds": time.perf_counter() - started,
        "matched_baseline_totals": {
            "baseline_purchased_mwh": math.fsum(row["baseline_purchased_mwh"] for row in rows),
            "baseline_total_cost_cny": math.fsum(row["baseline_total_cost_cny"] for row in rows),
            "optimistic_purchased_mwh": math.fsum(
                row["inventory_cases"]["matched_baseline"]["optimistic_purchased_mwh"] for row in rows
            ),
            "optimistic_total_cost_cny": math.fsum(
                row["inventory_cases"]["matched_baseline"]["optimistic_total_cost_cny"] for row in rows
            ),
        },
        "regions": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="directory containing summary.json and frozen regional inputs")
    parser.add_argument("--output", type=Path, help="new report path (default: print JSON)")
    args = parser.parse_args()
    report = json.dumps(screen_batch(args.baseline), indent=2, ensure_ascii=False, allow_nan=False)
    if args.output is None:
        print(report)
    else:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(report + "\n")


if __name__ == "__main__":
    main()
