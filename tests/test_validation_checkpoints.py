from collections import Counter
from copy import deepcopy

import pytest

from paph.benchmark import calibrate as study
from paph.cli import main
from paph.config import scenario_config
from paph.io import canonical, file_hash, fingerprint, read_json


@pytest.fixture
def tiny(monkeypatch):
    # Reduce the schedule, not the executor, metrics, fitting, ordering or selection.
    design = deepcopy(study.study_design())
    plan = design['calibration']['research']
    plan.update(scenarios=['tiny'], dataset_id='fixture', terminal_count=2, duration_s=12, score_from_s=6,
                grid={'horizon_steps': [1], 'candidate_limit': [2], 'risk_quantile': [0.8, 0.9]},
                validation={'seeds': [101], 'phase_s': 0}, library={'seeds': [201], 'phase_s': 7})
    extra = {'dt_plan': 1.0}
    monkeypatch.setenv('PAPH_JOBS', '1')
    monkeypatch.setattr(study, 'study_design', lambda: design)
    monkeypatch.setattr(study, 'scenario_config', lambda scenario, *, terminal_count, overrides: scenario_config(
        scenario, terminal_count=terminal_count, overrides={**extra, **overrides}))
    return plan, extra


def _order(plan):
    return [(seed, policy, params) for seed in plan['validation']['seeds']
            for policy, params in study.shuffled(study.parameter_trials(plan['grid']), 'validation', 'tiny', seed)]


def _observe(monkeypatch, stop=None):
    calls = []
    build = study.build_selector
    keys = study.study_design()['settings']['effective_parameters']

    def selector(policy, cfg):
        if stop is not None and len(calls) == stop:
            raise InterruptedError('interrupted before next simulation')
        calls.append((cfg.seed, policy, {k: cfg.planning.risk_quantile if k == 'risk_quantile' else getattr(cfg, k)
                                         for k in keys[policy]}))
        return build(policy, cfg)

    monkeypatch.setattr(study, 'build_selector', selector)
    return calls


def test_resume_only_missing_trials_with_original_order_metrics_and_selection(tmp_path, tiny, monkeypatch):
    plan, _ = tiny
    plan['validation']['seeds'].append(102)
    order = _order(plan)
    cut = len(order) // 2 + 2  # the first case is entirely cached on restart
    output, checkpoints = tmp_path / 'resumed', tmp_path / 'checkpoints'
    checkpoints.mkdir()
    # Old progress can contain every key but not a single metric.
    (checkpoints / 'jobs.jsonl').write_bytes(b''.join(canonical(['2026-12-02', 'done', ['tiny', *key]]) + b'\n'
                                                     for key in order))
    with monkeypatch.context() as patch:
        calls = _observe(patch, stop=cut)
        with pytest.raises(InterruptedError):
            study.calibrate('research', output, checkpoint_dir=checkpoints)
    assert calls == order[:cut] and not output.exists()
    records = list(checkpoints.glob('*/trials/*.json'))
    assert len(records) == cut
    persisted = {file.name: file.read_bytes() for file in records}
    (records[0].parent / '.pending-interrupted').write_bytes(b'{')

    with monkeypatch.context() as patch:
        calls = _observe(patch)
        world_calls = []
        build = study.build_world

        def world(cfg, **kwargs):
            world_calls.append(cfg.seed)
            return build(cfg, **kwargs)

        patch.setattr(study, 'build_world', world)
        study.calibrate('research', output, checkpoint_dir=checkpoints)
    assert calls == order[cut:]
    assert Counter(world_calls) == {101: 1, 102: 2, 201: 1}  # prefixes + one missing scoring world + library
    assert all(path.read_bytes() == persisted[path.name] for path in records)
    fresh = tmp_path / 'fresh'
    study.calibrate('research', fresh)
    rows = read_json(output / 'validation/metrics.json')
    assert [(r['seed'], r['policy_id'], r['parameters']) for r in rows] == order
    assert rows == read_json(fresh / 'validation/metrics.json')
    assert all(r['summary']['generated_bits'] > 0 and len(r['summary']['terminals']) == 2 for r in rows)
    assert read_json(output / 'selection.json') == read_json(fresh / 'selection.json')
    assert read_json(output / 'validation/scores.json') == read_json(fresh / 'validation/scores.json')
    context = next(checkpoints.glob('*/context.json'))
    descriptor = read_json(context)
    assert descriptor['provisional'] == {name: file_hash(output / 'validation' / name)
                                         for name in ('predictor.json', 'blocks.npz')}
    assert descriptor['provisional']['blocks.npz'] == read_json(output / 'validation/predictor.json')['predictor']['blocks_sha256']
    assert context.parent.name == fingerprint(descriptor)


def test_damaged_and_swapped_receipts_fail_closed(tmp_path, tiny, monkeypatch):
    output, checkpoints = tmp_path / 'result', tmp_path / 'checkpoints'
    with monkeypatch.context() as patch:
        _observe(patch, stop=2)
        with pytest.raises(InterruptedError):
            study.calibrate('research', output, checkpoint_dir=checkpoints)
    first, second = sorted(checkpoints.glob('*/trials/*.json'))
    changed = read_json(first)
    changed['row']['summary']['goodput_bps'] += 1
    for bad in (b'{', canonical(changed), second.read_bytes()):
        first.write_bytes(bad)
        with pytest.raises(ValueError, match='checkpoint'):
            study.calibrate('research', output, checkpoint_dir=checkpoints)
        assert not output.exists() and first.read_bytes() == bad


def test_same_labels_different_execution_recompute_instead_of_reusing(tmp_path, tiny, monkeypatch):
    plan, extra = tiny
    output, checkpoints = tmp_path / 'result', tmp_path / 'checkpoints'
    with monkeypatch.context() as patch:
        _observe(patch, stop=1)
        with pytest.raises(InterruptedError):
            study.calibrate('research', output, checkpoint_dir=checkpoints)
    original, = checkpoints.glob('*/trials/*.json')
    original_data = original.read_bytes()
    extra['execution'] = {'mode': 'bbm'}
    calls = _observe(monkeypatch)
    study.calibrate('research', output, checkpoint_dir=checkpoints)
    assert calls == _order(plan) and original.read_bytes() == original_data
    old = read_json(original)['identity']
    matches = [doc for p in checkpoints.glob('*/trials/*.json') if p != original
               if (doc := read_json(p)['identity'])['trial'] == old['trial']]
    new, = matches
    assert new['base_config_hash'] != old['base_config_hash'] and new['effective_config_hash'] != old['effective_config_hash']


def test_spawned_cli_workers_publish_reusable_real_rows(tmp_path, tiny, monkeypatch):
    plan, _ = tiny
    plan['validation']['seeds'].append(102)
    checkpoints, first, second = (tmp_path / n for n in ('checkpoints', 'spawned', 'reused'))
    monkeypatch.setenv('PAPH_JOBS', '2')
    assert main(['calibrate', '--profile', 'research', '--checkpoint-dir', str(checkpoints), '--output', str(first)]) == 0
    monkeypatch.setenv('PAPH_JOBS', '1')
    calls = _observe(monkeypatch, stop=0)
    study.calibrate('research', second, checkpoint_dir=checkpoints)
    assert not calls and read_json(second / 'validation/metrics.json') == read_json(first / 'validation/metrics.json')
    assert read_json(second / 'selection.json') == read_json(first / 'selection.json')


def test_research_only_disjoint_directory(tmp_path):
    for profile in ('demo', 'tle'):
        assert main(['calibrate', '--profile', profile, '--checkpoint-dir', str(tmp_path / 'ck'),
                     '--output', str(tmp_path / 'result')]) == 2
    for directory in (tmp_path / 'result', tmp_path / 'result' / 'ck', tmp_path):
        with pytest.raises(ValueError, match='disjoint'):
            study.calibrate('research', tmp_path / 'result', checkpoint_dir=directory)
    assert not (tmp_path / 'result').exists() and not (tmp_path / 'ck').exists()
