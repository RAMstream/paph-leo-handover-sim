import os
from multiprocessing import get_context

import pytest

from paph.benchmark import cases, runner
from paph.cli import main
from paph.io import file_hash, read_json
from paph.simulation.artifacts import verify


def _kill_during_second_case(output, ledger):
    second = runner.case_specs('smoke')[1].case_id
    save = cases.write_policy

    def interrupted(stage, manifest, policy, result):
        save(stage, manifest, policy, result)
        if manifest['case_id'] == second:
            os._exit(73)  # no finally blocks or normal publication/cleanup

    cases.write_policy = interrupted
    runner.benchmark('smoke', output, checkpoint_dir=ledger)


@pytest.fixture
def interrupted(tmp_path, monkeypatch):
    monkeypatch.setenv('PAPH_JOBS', '1')
    output, ledger = tmp_path / 'benchmark', tmp_path / 'ledger'
    child = get_context('spawn').Process(target=_kill_during_second_case, args=(output, ledger))
    child.start()
    try:
        child.join(60)
        assert child.exitcode == 73
    finally:
        if child.is_alive():
            child.kill()
            child.join()
    first, second = runner.case_specs('smoke')
    assert not output.exists() and [p.name for p in (ledger / 'cases').iterdir()] == [first.case_id]
    assert list(ledger.glob(f'.attempt-*/{second.case_id}/.run-*/policies/*/trace.npz'))
    return output, ledger, first, second


def test_resume_skips_complete_run_and_replaces_partial_case(interrupted, monkeypatch):
    output, ledger, first, second = interrupted
    retained = ledger / 'cases' / first.case_id / 'run'
    old_run = read_json(retained / 'manifest.json')
    assert old_run['status'] == 'succeeded'
    calls = []
    execute = cases.execute_case

    def observe(*args, **kwargs):
        calls.append(kwargs['case_id'])
        return execute(*args, **kwargs)

    monkeypatch.setattr(cases, 'execute_case', observe)
    assert main(['benchmark', '--profile', 'smoke', '--checkpoint-dir', str(ledger), '--output', str(output)]) == 0
    assert calls == [second.case_id]
    assert not list(ledger.glob('.attempt-*'))
    manifest = read_json(output / 'manifest.json')
    assert manifest['expected_case_ids'] == [first.case_id, second.case_id]
    published = output / 'cases' / first.case_id
    assert read_json(published / 'manifest.json') == old_run
    for spec in (first, second):
        record = read_json(output / manifest['case_manifests'][spec.case_id])
        assert record['policy_ids'] == list(spec.policy_ids) and record['calibration_scope'] == 'benchmark'
    assert not (published / 'calibration').exists()
    for item in old_run['artifacts'].values():
        assert (published / item['path']).samefile(retained / item['path'])
    assert verify(output) == dict(kind='benchmark', status='succeeded', verified=True, rerun=False,
                                  run_count=2, policy_count=len(first.policy_ids) + len(second.policy_ids))
    # Publishing the ledger again must not rewrite an already published benchmark or its cases.
    before = file_hash(output / 'manifest.json')
    other = runner.benchmark('smoke', output.with_name('second-publication'), checkpoint_dir=ledger)
    assert calls == [second.case_id] and other['case_manifest_hashes'] == manifest['case_manifest_hashes']
    assert file_hash(output / 'manifest.json') == before


def test_mismatched_context_symlink_and_corrupt_trace_fail_closed(interrupted, monkeypatch):
    output, ledger, first, _ = interrupted
    configure = runner.scenario_config
    with monkeypatch.context() as patch:
        def changed(scenario, *, terminal_count, overrides):
            return configure(scenario, terminal_count=terminal_count, overrides=overrides | {'execution': {'mode': 'bbm'}})
        patch.setattr(runner, 'scenario_config', changed)
        with pytest.raises(ValueError, match='context'):
            runner.benchmark('smoke', output, checkpoint_dir=ledger)
    run = ledger / 'cases' / first.case_id / 'run'
    trace = run / 'policies' / first.policy_ids[0] / 'trace.npz'
    external = ledger.parent / 'outside.npz'
    trace.rename(external)
    trace.symlink_to(external)
    with pytest.raises(ValueError, match='manifest member|Symlink'):
        runner.benchmark('smoke', output, checkpoint_dir=ledger)
    trace.unlink()
    external.rename(trace)
    with trace.open('ab') as stream:
        stream.write(b'corruption')
    with pytest.raises(ValueError, match='SHA-256'):
        runner.benchmark('smoke', output, checkpoint_dir=ledger)
    assert not output.exists() and not (ledger / 'cases' / runner.case_specs('smoke')[1].case_id).exists()


def test_failed_case_is_not_committed_and_is_retried(tmp_path, monkeypatch):
    monkeypatch.setenv('PAPH_JOBS', '1')
    first, second = runner.case_specs('smoke')
    output, ledger = tmp_path / 'published', tmp_path / 'ledger'
    simulate = cases.run_simulation
    with monkeypatch.context() as patch:
        def fail_one(selector, world, cfg, **kwargs):
            if cfg.seed == second.seed:
                raise ArithmeticError('interrupted policy calculation')
            return simulate(selector, world, cfg, **kwargs)
        patch.setattr(cases, 'run_simulation', fail_one)
        with pytest.raises(ValueError, match='case failed'):
            runner.benchmark('smoke', output, checkpoint_dir=ledger)
    assert not output.exists() and [p.name for p in (ledger / 'cases').iterdir()] == [first.case_id]
    executed = []
    def observe(selector, world, cfg, **kwargs):
        executed.append(cfg.seed)
        return simulate(selector, world, cfg, **kwargs)
    monkeypatch.setattr(cases, 'run_simulation', observe)
    assert runner.benchmark('smoke', output, checkpoint_dir=ledger)['status'] == 'succeeded'
    assert executed == [second.seed] * len(second.policy_ids)


def test_scaling_rejects_case_checkpoint_flag(tmp_path, capsys):
    output, ledger = tmp_path / 'benchmark', tmp_path / 'ledger'
    assert main(['benchmark', '--profile', 'scaling', '--output', str(output), '--checkpoint-dir', str(ledger)]) == 2
    assert 'timing sweep' in capsys.readouterr().err and not output.exists() and not ledger.exists()
