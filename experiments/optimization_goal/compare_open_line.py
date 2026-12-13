"""Test an open-ended line hypothesis on a chronological holdout, never rewrite the case."""

import argparse
import json
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path

import numpy as np
from pypower.makeYbus import makeYbus
from scipy.optimize import brentq

from oilfield_energy.field_data.xlsx_reader import read_xlsx


def no_load_power(base, r, x, charging):
    """Station power at unit sending voltage and zero external receiving current."""
    branch = np.array([[0, 1, r, x, charging, 0, 0, 0, 1, 0, 1, -360, 360]], dtype=float)
    buses = np.zeros((2, 13))
    buses[1, 0] = 1
    y, sending, _ = makeYbus(base, buses, branch)
    other = -y[1, 0] / y[1, 1]
    return base * np.conj((sending @ np.array([1, other]))[0])


def compare(data, base, r, x, nominal):
    time, kv, p, q, amps = data.T
    if (
        not np.isfinite(data).all() or not np.allclose(np.diff(time) * 24, 1, rtol=0, atol=1e-6)
        or (kv <= 0).any() or (amps < 0).any() or min(base, nominal, x) <= 0 or r < 0
    ):
        raise ValueError("invalid channel, clock or line constants")
    v2 = (kv / nominal) ** 2
    fit = np.arange(len(p)) < len(p) // 2
    active = p != 0
    reactive_only = ~active & (q != 0) & (amps > 0)
    zero = ~active & (q == 0) & (amps == 0)
    train = fit & reactive_only
    test = ~fit & reactive_only
    if not train.any() or not test.any():
        raise ValueError("missing training or evaluation samples")
    target = np.median(q[train] / v2[train])
    b = brentq(lambda value: no_load_power(base, r, x, value).imag - target, 0, 1 / x)
    rated = no_load_power(base, r, x, b)
    predicted = rated * v2
    current = abs(predicted) * 1000 / (np.sqrt(3) * kv)

    def scores(mask):
        def errors(actual, expected):
            residual = np.abs(actual[mask] - expected[mask])
            return dict(mae=residual.mean(), max=residual.max(), p95=np.quantile(residual, 0.95))

        return dict(
            count=int(mask.sum()), p_mw=errors(p, predicted.real), q_mvar=errors(q, predicted.imag),
            amps=errors(amps, current), constant_q_mvar=errors(q, np.full_like(q, np.median(q[train]))),
        )

    return dict(
        samples=len(p), nonzero_p=int(active.sum()), station_export=int((p > 0).sum()),
        station_import=int((p < 0).sum()), zero_exchange=int(zero.sum()),
        unclassified=int((~(zero | reactive_only | active)).sum()), train_reactive_only=int(train.sum()),
        holdout_reactive_only=scores(test), holdout_all=scores(~fit),
        first_day_station_export=int((p[:24] > 0).sum()), first_day_reactive_only=int(reactive_only[:24].sum()),
        rated_p_mw=rated.real, rated_q_mvar=rated.imag, total_charging_pu=b,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("case", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--line", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--columns", required=True, help="Time, voltage, P, Q, current as five column letters")
    args = parser.parse_args()
    t, u, p, q, i = args.columns
    sheet, = [s for s in read_xlsx(args.workbook) if args.line in str(s.rows[0].get(p + "1"))]
    for col, label in ((u, "线电压"), (p, "有功值"), (q, "无功值"), (i, "电流值")):
        header = str(sheet.rows[0][col + "1"])
        if label not in header or (col != u and args.line not in header):
            raise ValueError("wrong channel")
    data = np.array([[row[c + str(n)] for c in (t, u, p, q, i)] for n, row in enumerate(sheet.rows[1:], 2)], float)
    data[:, 2:4] /= 1000
    network = json.loads(args.case.read_bytes())["fleet_profile"]["network"]
    branch, = [b for b in network["branches"] if b["branch_id"] == args.branch]
    voltages = {b["nominal_voltage_kv"] for b in network["buses"]
                if b["bus_id"] in (branch["from_bus_id"], branch["to_bus_id"])}
    if branch["kind"] != "line" or len(voltages) != 1:
        raise ValueError("expected equal nominal voltages on a line")
    result = dict(
        scope="sensitivity_only_kV_kW_kvar_A_assumptions_no_topology_inference",
        workbook_sha256=sha256(args.workbook.read_bytes()).hexdigest(),
        case_sha256=sha256(args.case.read_bytes()).hexdigest(), script_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        pypower=version("PYPOWER"), sheet=sheet.name, columns=args.columns, branch=args.branch,
        **compare(data, network["base_mva"], branch["r_pu"], branch["x_pu"], voltages.pop()),
    )
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
