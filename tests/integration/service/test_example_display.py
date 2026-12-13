"""Real controller commits are observed, never reconstructed by the display feed."""
from types import SimpleNamespace
import pytest
from oilfield_energy.bootstrap.adapters import simulation_reference
from oilfield_energy.live_journal import LiveJournal, read_live
from oilfield_energy.bootstrap.adapters.cluster_rolling import RollingClusterEngine
from oilfield_energy.bootstrap.adapters.cluster_safety import ClusterSafetyPort
from oilfield_energy.bootstrap.adapters.cluster_execution import execution_inputs
from oilfield_energy.workflows.cluster_execution.contracts import ExecutionPolicy, RollingUpdate
from oilfield_energy.bootstrap.adapters.cluster_live import ClusterLiveEvent
from tests.support.cluster_safety import safety_domain
from tests.support.reserve_case import stationary_reserve_case


def test_regular_cluster_records_reference_inputs_after_applying_load_events(monkeypatch):
    from oilfield_energy import service
    from oilfield_energy.bootstrap.adapters.patent2_example import build_example

    case = build_example("normal")
    request = service.ResearchSimulationRequest.model_validate({
        "scenario_type": "cluster_coordination",
        "steps": 4,
        "events": [{
            "event_id": "extra-load", "event_type": "load_surge",
            "target": "SC", "time_axis": "clock_minute",
            "start": 0, "end": 15, "magnitude": 1.1,
        }],
    })
    events = []

    class ReachedSolver(Exception):
        pass

    def stop_at_reference(prepared, *_args, **kwargs):
        assert kwargs["storage_enabled"] is True
        assert len(events) == 1
        captured = ClusterLiveEvent.model_validate({"sequence": 1, **events[0]}).root
        assert captured.kind == "cluster_run_inputs"
        assert captured.inputs.interval_minutes == 15
        assert captured.inputs.duration_minutes == 60
        assert [region.name for region in captured.inputs.regions] == [
            region.name for region in prepared.microgrids
        ]
        grid = prepared.microgrids[0]
        assert captured.inputs.regions[0].load_p_mw == {
            bus: tuple(values) for bus, values in grid.load_p_mw.items()
        }
        assert any(
            series[0] > case.microgrids[0].load_p_mw[bus][0]
            for bus, series in grid.load_p_mw.items()
        )
        raise ReachedSolver

    monkeypatch.setattr(simulation_reference, "_solve", stop_at_reference)
    with pytest.raises(ReachedSolver):
        service.run_simulation(request, input_case=case, live_callback=events.append)


@pytest.mark.parametrize('stop', [None, 'before_commit', 'external_failure'])
def test_cluster_live_is_emitted_after_real_joint_commits(tmp_path, stop):
    case = stationary_reserve_case()
    domain = safety_domain()
    _, plants = execution_inputs(case, packaged=False, events=[])
    policy = ExecutionPolicy(update_minutes=1, horizon_minutes=2)
    port = ClusterSafetyPort(case, policy, True, plants, domain=domain)
    if stop == 'external_failure':
        from tests.support.cluster_safety import observed
        from tests.support.external_inputs import cluster_external

        port.observed = lambda minute: observed(domain, minute)
        port.external = lambda minute: cluster_external(domain, port.observed(minute), minute, load_factor=20)
    engine = RollingClusterEngine.__new__(RollingClusterEngine)
    engine.safety = port
    engine.safety_domain = domain
    engine.safety_failure = ''
    engine.names = tuple(r.region for r in domain.regions)
    engine.total = 2
    engine.policy = policy
    engine.progress = lambda _: None
    engine.rolling_progress = None
    engine.live = LiveJournal(tmp_path).publish
    engine.trace = None
    engine._sync_safety()
    engine.prepare = lambda start, end, horizon: RollingUpdate(
        start_minute=start, end_minute=end, horizon_end_minute=horizon,
        status='unknown', continuation_available=True, reason='economic solver unavailable',
    )
    advance = port.advance
    def commit(reason):
        if stop == 'before_commit' and port.controller.minute == 1:
            raise ValueError('test stop before next commit')
        advance(reason)
    port.advance = commit
    engine.run()
    events = read_live(tmp_path)['events']
    for event in events:
        ClusterLiveEvent.model_validate(event)
    assert events[0]['kind'] == 'cluster_initial'
    assert 'status' not in events[0]  # No fabricated overall success.
    cycles = [e for e in events if e['kind'] == 'cluster_cycle']
    assert len(cycles) == (1 if stop else 2)
    assert [e['minute'] for e in cycles] == list(range(1, len(cycles) + 1))
    assert [e['step'] for e in cycles] == [s.model_dump(mode='json') for s in engine.safety_evidence().steps]
    if stop == 'external_failure':
        assert cycles[0]['step']['external_continuation'] == 'unproven'
        assert not cycles[0]['pcc']
        assert len(cycles[0]['step']['simulation'][0]['device']['samples']) == 61
        return
    for i, event in enumerate(cycles):
        for region in engine.names:
            assert event['pcc'][region] == list(port.outputs[region][i])
    for region in engine.names:
        archived = port.minute_evidence(region, engine.total)
        assert list(archived.p_target_samples_mw) == [e['pcc'][region][2] for e in cycles]
        assert list(archived.q_target_samples_mvar) == [e['pcc'][region][3] for e in cycles]
    windows = [e['window'] for e in events if e['kind'] == 'cluster_window']
    assert windows[0]['actual_end_energy_mwh'] == {}
    assert windows[-1] == engine.updates[-1].model_dump(mode='json')
    if not stop:
        name = engine.names[0]
        p, q, _, _ = port.outputs[name][1]
        port.outputs[name][1] = (p, q, 1.23, 0.1)
        archived = port.minute_evidence(name, engine.total)
        assert archived.p_target_samples_mw == (None, 1.23)
        assert archived.q_target_samples_mvar == (None, 0.1)
        assert archived.p_target_mw == ()  # Preserve the old complete-series contract.


def test_single_preview_uses_the_same_domain_as_formal_execution(monkeypatch):
    from oilfield_energy.bootstrap.adapters.single_example import describe_single_example
    from oilfield_energy.bootstrap.adapters import single_unified
    from oilfield_energy.bootstrap.adapters.project_dataset import build_synthetic_case
    from oilfield_energy.bootstrap.adapters.single_planning import single_execution_policy
    preview = describe_single_example()
    captured = {}
    class ReachedExecution(Exception):
        pass
    def enter(domain, initial, **kwargs):
        captured.update(domain=domain, initial=initial, total=kwargs['total_steps'])
        kwargs['live']({'kind': 'initial'})
        raise ReachedExecution()
    monkeypatch.setattr(single_unified, 'run_unified_feedback', enter)
    with pytest.raises(ReachedExecution):
        single_unified.run_unified_single(build_synthetic_case(8), SimpleNamespace(
            microgrids={'SC': {'storage_energy_mwh': [2.5] * 9}}), 'SC',
            storage_enabled=True, time_limit_seconds=60, packaged_inputs=True, events=[],
            policy=single_execution_policy(None), live=lambda event: captured.update(event=event))
    assert captured['domain'] == preview.domain
    assert captured['initial'] == preview.initial
    assert captured['total'] == preview.total == 1440
    assert captured['event']['input_forecast'] == preview.input_forecast.model_dump(mode='json')
    assert preview.input_forecast.step_minutes == preview.update_steps
    payload = preview.model_dump(mode='json')
    assert {'input_basis', 'dataset_id', 'dataset_revision'}.isdisjoint(payload)
    assert 'bound_source' not in payload['domain']
    assert payload['dataset_sha256']
