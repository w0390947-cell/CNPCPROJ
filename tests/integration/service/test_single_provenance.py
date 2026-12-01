"""Input identity belongs to the run, including live, failed and historical records."""
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from oilfield_energy.bootstrap.adapters.project_dataset import build_synthetic_case
from oilfield_energy.bootstrap.adapters.single_planning import single_execution_policy
from oilfield_energy.bootstrap.adapters.single_provenance import capture_single_inputs
from oilfield_energy.service import SimulationResult
from oilfield_energy.workflows.single_execution.contracts import SingleExecution, UnifiedExecution
from oilfield_energy.workflows.single_execution.contracts_provenance import SingleInputRecord


def test_input_capture_freezes_values_and_detects_snapshot_tampering():
    case = build_synthetic_case(8)
    request = {'solver': {'time_limit_seconds': 60}}
    record = capture_single_inputs(case, single_execution_policy(None), {'request': request}).record
    request['solver']['time_limit_seconds'] = 90
    snapshot = json.loads(record.input_snapshot_json)
    assert snapshot['request']['solver']['time_limit_seconds'] == 60
    assert snapshot['reference_case_after_events']['dataset_sha256'] == record.dataset_sha256
    assert record.input_sha256 != record.dataset_sha256
    assert record.code_snapshot_phase == 'before_run'
    assert record.runtime_versions['python']
    assert record.runtime_versions['pyscipopt']
    assert record.snapshot_scope == 'reference_only'
    assert {'dataset_id', 'dataset_revision', 'input_basis'}.isdisjoint(record.model_dump())
    SingleInputRecord.model_validate_json(record.model_dump_json())
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        SingleInputRecord.model_validate({**record.model_dump(), 'input_snapshot_json': record.input_snapshot_json + ' '})


def test_live_and_final_record_share_complete_pre_execution_inputs(monkeypatch, tmp_path):
    from oilfield_energy.bootstrap.adapters import single_unified
    from oilfield_energy.live_journal import LiveJournal, read_live
    case = build_synthetic_case(8)
    policy = single_execution_policy(None)
    capture = capture_single_inputs(case, policy, {'request': {'region': 'SC'}})
    captured = {}
    reference = SimpleNamespace(microgrids={'SC': {'storage_energy_mwh': [2.5] * 9}})

    def feedback(domain, initial, **kwargs):
        # Exercise recording around the controller boundary without a full-day solve.
        captured.update(domain=domain, initial=initial)
        kwargs['live']({'kind': 'initial', 'domain': domain.model_dump(mode='json')})
        return UnifiedExecution(
            domain=domain, initial=initial, status='unproven',
            requested_steps=kwargs['total_steps'], update_steps=kwargs['update_steps'],
            tracking_status='not_assessed', terminal_proof_digest='',
            hard_task={'guarantee': 'unproven', 'outcome': 'pending'},
        )
    monkeypatch.setattr(single_unified, 'run_unified_feedback', feedback)
    result = single_unified.run_unified_single(
        case, reference, 'SC', storage_enabled=True, time_limit_seconds=60,
        packaged_inputs=True, events=[], policy=policy, input_capture=capture,
        live=LiveJournal(tmp_path).publish,
    )
    record = result.input_record
    assert record is not None
    live = read_live(tmp_path)['events'][0]
    assert live['input_record'] == record.model_dump(mode='json')
    assert {'dataset_id', 'dataset_revision', 'input_basis'}.isdisjoint(live['input_record'])
    assert 'bound_source' not in live['domain']
    assert 'input_basis' not in result.model_dump(mode='json')
    assert record.code_sha256 == capture.record.code_sha256
    assert record.recorded_at == capture.record.recorded_at
    assert record.snapshot_scope == 'reference_and_execution'
    snapshot = json.loads(record.input_snapshot_json)
    inputs = snapshot['execution_inputs']
    assert inputs['domain'] == captured['domain'].model_dump(mode='json')
    assert inputs['initial_state'] == captured['initial'].model_dump(mode='json')
    assert inputs['input_forecast'] == result.input_forecast.model_dump(mode='json')
    assert inputs['reference_storage_energy_mwh'] == [2.5] * 9
    assert inputs['total_steps'] == 1440
    assert inputs['intraday_case']['time_hours']
    assert inputs['plant_inputs']['load_p']
    assert record.input_sha256 == sha256(record.input_snapshot_json.encode()).hexdigest()
    restored = SingleExecution.model_validate_json(result.model_dump_json())
    assert restored.input_record == record
    old = result.model_dump(mode='json')
    del old['input_record']
    assert SingleExecution.model_validate_json(json.dumps(old)).input_record is None


def test_legacy_display_fields_are_accepted_by_the_reader_and_omitted_on_output():
    path = Path(__file__).resolve().parents[2] / 'fixtures/jobs/historical-single-result.json'
    old = json.loads(path.read_bytes())
    result = SimulationResult.model_validate_json(json.dumps(old))
    data = result.model_dump(mode='json')
    assert {'dataset_id', 'dataset_revision'}.isdisjoint(data['metadata'])
    assert data['metadata']['dataset_sha256'] == old['metadata']['dataset_sha256']
    execution = data['single_execution']
    assert 'input_basis' not in execution
    assert 'bound_source' not in execution['unified']['domain']
    SimulationResult.model_validate_json(result.model_dump_json())


def test_public_live_reader_omits_legacy_labels_without_rewriting_event(tmp_path):
    from oilfield_energy.live_journal import LiveJournal, read_live

    case = build_synthetic_case(8)
    record = capture_single_inputs(case, single_execution_policy(None), {}).record
    journal = LiveJournal(tmp_path)
    journal.publish({
        'kind': 'initial',
        'input_record': {
            **record.model_dump(mode='json'),
            'dataset_id': case.dataset_id,
            'dataset_revision': case.dataset_revision,
            'input_basis': 'archived basis',
        },
        'domain': {'context_id': 'archived context', 'bound_source': 'archived source'},
    })
    path = journal.directory / '00000001.json'
    raw_event = path.read_bytes()
    event = read_live(tmp_path)['events'][0]
    assert event['input_record'] == record.model_dump(mode='json')
    assert event['domain'] == {'context_id': 'archived context'}
    assert path.read_bytes() == raw_event


def test_service_captures_request_and_code_before_first_solve(monkeypatch):
    from oilfield_energy import service
    from oilfield_energy.bootstrap.adapters import single_fleet_execution, single_interval

    records = []
    capture = single_fleet_execution.SingleInputRecord

    def save(**kwargs):
        record = capture(**kwargs)
        records.append(record)
        return record

    class ReachedSolver(Exception):
        pass

    def solve(*args, **kwargs):
        assert len(records) == 1
        raise ReachedSolver()

    monkeypatch.setattr(single_fleet_execution, "SingleInputRecord", save)
    monkeypatch.setattr(single_interval, "solve_intervals", solve)
    request = service.SimulationRequest(steps=2)
    with pytest.raises(ReachedSolver):
        service.run_simulation(request)
    snapshot = json.loads(records[0].input_snapshot_json)
    assert snapshot["request"]["steps"] == 2
    assert snapshot["request"]["solver"]["quality_policy"] == "quality-first-v1"
    assert snapshot["execution_policy"]["computation_quality"]["solve_seconds"] == [180, 600, 1800]
    assert snapshot["execution_inputs"]["initial_state"]
    assert records[0].code_snapshot_phase == "before_run"
