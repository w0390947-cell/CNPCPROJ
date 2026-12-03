from oilfield_energy.modules.power_flow.api import ExecutionNetworkMonitor
from oilfield_energy.modules.power_flow.contracts import (
    ACPointObservation,
    EnvelopeBranch,
    ExecutionNetworkFinding,
)
from tests.support.path_sampling import network


def test_point_checks_distinguish_reverse_from_import_and_deduplicate_by_minute():
    grid = network().model_copy(
        update={
            "pcc_min_mw": 0.2,
            "pcc_max_mw": 3,
            "buses": ("root", "load"),
            "shunt_q_mvar": (0, 0),
            "voltage_min_pu": 0.95,
            "voltage_max_pu": 1.05,
            "branches": (
                EnvelopeBranch(parent=0, child=1, r_pu=0, x_pu=0, tap=1, rating_mva=2),
            ),
        }
    )
    monitor = ExecutionNetworkMonitor(
        grid, ("tie",), sample_seconds=10, power_factor_warning=0.9
    )
    point = ACPointObservation(
        pcc_p_mw=0.1,
        pcc_q_mvar=0.2,
        voltage_pu=(1, 0.94),
        sending_mva=(1,),
        receiving_mva=(2.01,),
    )
    monitor.record(0, 0, point.model_copy(update={"pcc_p_mw": 3.1}))
    monitor.record(0, 10, point.model_copy(update={"pcc_p_mw": -0.01}))
    monitor.record(0, 20, point.model_copy(update={"pcc_p_mw": -0.05}))
    monitor.record(0, 30, point)
    monitor.finish_minute(0)
    monitor.record_noncertification(
        ExecutionNetworkFinding(minute=1, sample_second=10, reason="wide AC box")
    )
    monitor.record_gap(
        ExecutionNetworkFinding(minute=1, sample_second=20, reason="missing AC sample")
    )
    result = monitor.result(2, 1, None, certification_performed=True)
    rows = {r.kind: r for r in result.checks}
    assert all(r.violation_minutes == r.assessed_minutes == 1 for r in rows.values())
    assert rows["reverse_flow"].first.sample_second == 10
    assert rows["import_above_maximum"].first.value == 3.1
    assert rows["import_below_minimum"].first.sample_second == 30
    assert rows["voltage"].first.component == "load"
    assert rows["branch_capacity"].first.component == "tie"
    assert result.unproven_minutes == 1 and result.first_unproven.minute == 1
    assert (
        result.missing_point_minutes == 1
        and result.first_missing_point.sample_second == 20
    )
