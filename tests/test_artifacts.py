import json
import shutil

import numpy as np
import pytest

from paph.benchmark import cases
from paph.config import scenario_config
from paph.environment.scenario import build_world
from paph.io import file_hash, read_json, write_json
from paph.planning.calibration import CalibrationTrace, fit_calibration, save_calibration
from paph.simulation.artifacts import finish_run, start_run, verify


POLICY = 'strongest_signal'


def tiny(**kwargs):
    return scenario_config('tiny', overrides={'duration_s': 2.0, 'dt_plan': 1.0, **kwargs})


@pytest.fixture()
def run(tmp_path):
    dest = tmp_path / 'run'
    cases.execute_case(tiny(), [POLICY], dest)
    return dest


def _calibrate(cfg, dest):
    world = build_world(tiny(duration_s=8.0, seed=11))
    geo = world.geometry
    obs = CalibrationTrace(geo.full_sat_ids, geo.site_ids, world.background_load[:16], world.site_attenuation_db[:16])
    hashes = save_calibration(fit_calibration(geo, cfg, [obs]), dest)
    write_json(dest / 'selection.json', {'purpose': 'fixture', 'strongest_baseline': None})
    hashes['selection.json'] = file_hash(dest / 'selection.json')
    write_json(dest / 'manifest.json', {'dataset_id': cfg.orbit_dataset_id, 'calibration_hash': hashes['predictor.json'],
                                        'selection_hash': hashes['selection.json'],
                                        'artifacts': {name: {'path': name, 'sha256': h} for name, h in hashes.items()}})


def test_rerun_uses_archived_inputs_after_relocation(tmp_path):
    original = tmp_path / 'initial'
    cfg = tiny()
    calibration = tmp_path / 'training'
    _calibrate(cfg, calibration)
    # Different horizon changes the actual shared geometry tail. Losing this override would change the replay.
    manifest = cases.execute_case(cfg, [POLICY, 'risk_aware_mpc'], original, calibration=calibration,
                                  policy_configs={'risk_aware_mpc': cfg.model_copy(update={'horizon_steps': 3})})
    shutil.rmtree(calibration)
    dest = tmp_path / 'relocated'
    original.rename(dest)
    before = {p: file_hash(p) for p in dest.rglob('*') if p.is_file()}
    report = verify(dest, rerun=True)
    assert report['status'] == 'succeeded' and report['policy_count'] == 2
    assert report['verified'] and report['rerun']
    assert before == {p: file_hash(p) for p in dest.rglob('*') if p.is_file()}
    assert list(dest.rglob('exogenous.npz')) == [dest / 'exogenous.npz']
    with np.load(dest / manifest['exogenous'], allow_pickle=False) as data:
        assert all(data[k].dtype.kind in 'biuf' for k in data.files)
        ids = [row.tobytes().rstrip(b'\x00').decode('utf-8') for row in data['terminal_ids']]
        assert ids == [t.id for t in cfg.terminals]
    for policy, info in manifest['policies'].items():
        summary = read_json(dest / info['summary'])
        assert summary['delivered_bits'] > 0 and summary['planning_p95_s'] >= 0
        events = [json.loads(line) for line in (dest / info['events']).read_bytes().splitlines()]
        ledger = [e for e in events if e['type'] == 'resource_interval']
        with np.load(dest / info['trace']) as data:
            assert np.array_equal([e['time_s'] for e in ledger], data['start_s'])
            assert [e['trace_row'] for e in ledger] == list(range(len(data['start_s'])))
        if policy == 'risk_aware_mpc':
            assert summary['solver_stage_status_counts']
    with pytest.raises(FileExistsError):
        cases.execute_case(cfg, [POLICY], dest)


def test_verify_finds_changed_trace_hash(run):
    with (run / 'policies' / POLICY / 'trace.npz').open('ab') as stream:
        stream.write(b'corrupt')
    with pytest.raises(ValueError, match='SHA-256'):
        verify(run)


def test_verify_recomputes_summary_even_with_updated_artifact_hash(run):
    manifest = read_json(run / 'manifest.json')
    info = manifest['artifacts']['summary:' + POLICY]
    summary = read_json(run / info['path'])
    summary['goodput_bps'] = 0
    write_json(run / info['path'], summary)
    info['sha256'] = file_hash(run / info['path'])
    write_json(run / 'manifest.json', manifest)
    with pytest.raises(ValueError, match='Summary does not reproduce'):
        verify(run)


@pytest.mark.parametrize('attack', ['path', 'symlink', 'unlisted'])
def test_rejects_unsafe_or_unlisted_references(run, attack):
    manifest = read_json(run / 'manifest.json')
    if attack == 'unlisted':
        manifest['policies'][POLICY]['events'] = manifest['config']
    else:
        source = run / manifest['config']
        outside = run.parent / 'outside.json'
        source.rename(outside)
        if attack == 'symlink':
            source.symlink_to(outside)
        else:
            manifest['artifacts']['config']['path'] = '../outside.json'
    write_json(run / 'manifest.json', manifest)
    with pytest.raises(ValueError, match='member|Unlisted'):
        verify(run)


def test_rerun_finds_changed_decisions_despite_valid_integrity(run):
    manifest = read_json(run / 'manifest.json')
    entry = manifest['artifacts']['events:' + POLICY]
    path = run / entry['path']
    events = [json.loads(line) for line in path.read_bytes().splitlines()]
    next(e for e in events if e['type'] == 'proposal')['requested_rate_bps'] = 0
    path.write_text(''.join(json.dumps(e, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'
                            for e in events), encoding='utf-8')
    entry['sha256'] = file_hash(path)
    write_json(run / 'manifest.json', manifest)
    assert verify(run)['verified']
    with pytest.raises(ValueError, match='Rerun changed decisions'):
        verify(run, rerun=True)


def test_interactive_record_recomputes_metrics_but_never_resolves(tmp_path):
    dest = tmp_path / 'interactive'
    cases.execute_case(tiny(planning={'budget_mode': 'interactive'}), [POLICY], dest)
    assert verify(dest)['status'] == 'succeeded'
    with pytest.raises(ValueError, match='interactive'):
        verify(dest, rerun=True)


def test_incomplete_outcome_is_not_a_successful_dataset(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise ArithmeticError('simulation failure')

    monkeypatch.setattr(cases, 'run_simulation', fail)
    dest = tmp_path / 'incomplete'
    manifest = cases.execute_case(tiny(), [POLICY], dest)
    assert manifest['policies'][POLICY]['error'] == 'ArithmeticError'
    report = verify(dest)
    assert report['status'] == 'incomplete' and report['policy_count'] == 0
    manifest['status'] = 'succeeded'
    write_json(dest / 'manifest.json', manifest)
    with pytest.raises(ValueError, match='completeness'):
        verify(dest)


def test_verify_recurses_once_per_case_and_binds_shared_calibration(tmp_path):
    bench = tmp_path / 'bench'
    shared = bench / 'calibration'
    cfg = tiny()
    _calibrate(cfg, shared)
    info = cases.execute_case(cfg, [POLICY], bench / 'cases' / 'one', case_id='one', calibration=shared,
                              shared_calibration=True)
    child = bench / 'cases' / 'one' / 'manifest.json'
    write_json(bench / 'summary.json', {POLICY: read_json(child.parent / info['policies'][POLICY]['summary'])})
    summaries = {'summary': {'path': 'summary.json', 'sha256': file_hash(bench / 'summary.json')}}
    manifest = {'schema_version': 2, 'kind': 'benchmark', 'benchmark_id': 'b', 'profile': 'smoke',
                'status': 'succeeded', 'expected_case_ids': ['one'], 'artifacts': summaries, 'summary_artifacts': summaries,
                'case_manifests': {'one': 'cases/one/manifest.json'}, 'case_manifest_hashes': {'one': file_hash(child)},
                **{k: info[k] for k in ('calibration_hash', 'selection_hash', 'calibration_manifest_hash')}}
    write_json(bench / 'manifest.json', manifest)
    assert not (child.parent / 'calibration').exists()
    assert verify(bench, rerun=True)['policy_count'] == 1
    assert verify(child.parent)['status'] == 'succeeded'
    manifest['expected_case_ids'].append('missing')
    write_json(bench / 'manifest.json', manifest)
    with pytest.raises(ValueError, match='completeness'):
        verify(bench)
    manifest['status'] = 'incomplete'
    write_json(bench / 'manifest.json', manifest)
    assert verify(bench)['status'] == 'incomplete'
    (shared / 'blocks.npz').write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='Calibration artifact SHA-256'):
        verify(bench)


def test_frozen_dataset_inputs_are_stored_as_relative_members(tmp_path):
    external = tmp_path / 'dataset'
    external.mkdir()
    source = external / 'original.tle'
    source.write_bytes(b'Test for copying frozen input files, not orbital propagation.\n')
    dataset = external / 'frozen.json'
    write_json(dataset, {'artifacts': {'original': {'path': 'original.tle', 'sha256': file_hash(source)}}})
    cfg = tiny()
    world = build_world(cfg)
    cfg = cfg.model_copy(update={'constellation': cfg.constellation.model_copy(update={'dataset_path': dataset})})
    stage = tmp_path / 'archive'
    stage.mkdir()
    manifest = start_run(stage, cfg, world, [POLICY], run_id='r', case_id='c', calibration=None, policy_configs={},
                         shared_calibration=False)
    manifest['policies'][POLICY] = {'status': 'failed', 'error': 'NoPropagation'}
    finish_run(stage, manifest)
    assert read_json(stage / manifest['config'])['constellation']['dataset_path'] == 'dataset/frozen.json'
    assert file_hash(stage / 'dataset' / 'original.tle') == file_hash(source)
    shutil.rmtree(external)
    assert verify(stage)['status'] == 'incomplete'
