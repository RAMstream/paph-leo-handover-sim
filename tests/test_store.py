"""Published small cases exercise the HTTP store's projections against original evidence."""
from collections import Counter
from importlib.resources import files
import os
from pathlib import Path
import shutil
from zipfile import ZipFile

import numpy as np
import pytest

from paph.api.errors import ApiError
from paph.api.store import ResultStore
from paph.benchmark import cases
from paph.benchmark.statistics import summarize_benchmark
from paph.config import scenario_config
from paph.io import file_hash, read_json, write_json
from paph.simulation.artifacts import verify


P = 'strongest_signal'
POLICIES = [P, 'max_visible']


def tiny(**changes):
    return scenario_config('tiny', overrides={'duration_s': 3.0, 'execution': {'confirm_delay_s': 0.3}, **changes})


@pytest.fixture
def published(tmp_path):
    path = tmp_path / 'runs' / '.private-publication'
    doc = cases.execute_case(tiny(), POLICIES, path)
    store = ResultStore(tmp_path)
    assert store.runs() == []
    final = path.parent / 'cli-supplied-name'
    path.rename(final)
    assert [r['run_id'] for r in store.runs()] == [doc['run_id']]
    return store, doc['run_id'], final


def test_trace_preserves_extrema_boundaries_and_filtered_state(published):
    store, rid, path = published
    summary = store.summary(rid)
    uid, other = summary['axes']['terminal_ids']
    for p, r in summary['policies'].items():
        assert r['metrics'] == read_json(path / 'policies' / p / 'summary.json')
    joined, = store.events(rid, P, uid, type='connected')['items']
    c = joined['time_s']
    before = store.trace(rid, P, uid, at_s=c - 1e-7)['frame']['terminals'][0]
    assert before['active'] is None and before['pending'] == joined['active'] and before['confirm_at_s'] == c
    series = store.trace(rid, P, uid, max_points=1, at_s=c)
    frame, bucket = series['frame'], series['buckets'][0]
    assert frame['time_s'] == c and [u['id'] for u in frame['terminals']] == [uid]
    assert frame['terminals'][0]['active'] == joined['active'] and frame['terminals'][0]['pending'] is None
    assert {x['site_id'] for x in frame['candidates']} == {frame['terminals'][0]['site_id']}
    assert bucket['outage'] == [0, 1] and bucket['markers']['connected'] == 1
    with np.load(path / 'policies' / P / 'trace.npz') as t:
        i = t['start_s'].searchsorted(c)
        q = t['queue_bits'][:, 0].sum(axis=1)
        g = t['delivered_bits'][:, 0].sum(axis=1) / (t['end_s'] - t['start_s'])
        assert bucket['queue_bits'] == [min(q), max(q)] and bucket['goodput_bps'] == [min(g), max(g)]
        assert frame['satellites'][0]['used_s'] == t['sat_used_s'][i, 0]
        assert frame['gateways'][0]['reserved_bits'] == t['gateway_reserved_bits'][i, 0]
    site2 = store.trace(rid, P, other, at_s=c)['frame']
    assert [v['elevation_deg'] for v in site2['candidates']] == [57.]
    assert site2['satellites'] == frame['satellites'] and site2['gateways'] == frame['gateways']
    window = store.trace(rid, P, from_s=.2, to_s=.31, max_points=2)
    assert window['buckets'][0]['start_s'] == .2 and window['buckets'][-1]['end_s'] == .31
    assert store.trace(rid, P, from_s=3.)['frame']['time_s'] < 3.
    assert store.trace(rid, P, from_s=c, to_s=c)['frame']['time_s'] == c
    for invalid in [{'max_points': 2001}, {'from_s': 4}, {'to_s': float('nan')}, {'at_s': -1}]:
        with pytest.raises(ApiError) as err:
            store.trace(rid, P, **invalid)
        assert err.value.status == 422


def test_event_cursor_is_exclusive_with_interleaved_terminals(published):
    store, rid, _ = published
    uid = store.summary(rid)['axes']['terminal_ids'][0]
    events = store.events(rid, P, uid)['items']
    after, seen = 0, []
    while after is not None:
        page = store.events(rid, P, uid, after=after, limit=1)
        assert len(page['items']) == 1
        seen += page['items']
        after = page['next_after']
    assert seen == events and all(v['ue_id'] == uid for v in seen)
    marks = store.trace(rid, P, uid, max_points=1)['buckets'][0]['markers']
    assert marks == Counter(e['type'] for e in seen)
    assert store.events(rid, P, type='connected', from_s=.3, to_s=.3)['items'] == [
        e for e in store.events(rid, P)['items'] if e['time_s'] == .3 and e['type'] == 'connected']
    with pytest.raises(ApiError) as err:
        store.events(rid, P, limit=501)
    assert err.value.status == 422


def test_only_verified_declared_artifacts_are_downloaded(published, tmp_path):
    store, rid, path = published
    (path / 'secret.txt').write_text('private')
    archive, filename, temporary = store.artifact('run', rid, 'bundle')
    assert filename.endswith('.zip') and temporary
    try:
        with ZipFile(archive) as z:
            assert 'secret.txt' not in z.namelist()
            z.extractall(tmp_path / 'moved')
        assert verify(tmp_path / 'moved')['policy_count'] == 2
    finally:
        archive.unlink()
    for key in ('secret.txt', '../config.json', 'policies/strongest_signal/trace.npz'):
        with pytest.raises(ApiError) as err:
            store.artifact('run', rid, key)
        assert err.value.status == 404
    config, _, temporary = store.artifact('run', rid, 'config')
    assert not temporary
    config.write_bytes(config.read_bytes() + b' ')
    with pytest.raises(ApiError) as err:
        store.artifact('run', rid, 'config')
    assert err.value.status == 409 and str(tmp_path) not in str(err.value)


def test_same_size_rewrite_invalidates_cached_download_hash(published):
    store, rid, _ = published
    path, _, _ = store.artifact('run', rid, 'config')
    original = path.stat()
    path.write_bytes(path.read_bytes().replace(b'tiny', b'edit', 1))
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns + 1_000_000_000))
    assert path.stat().st_size == original.st_size
    with pytest.raises(ApiError) as err:
        store.artifact('run', rid, 'config')
    assert err.value.status == 409


@pytest.mark.parametrize('bad', ['symlink', 'policy', 'axis', 'permuted-axis', 'path', 'listing-root'])
def test_skips_invalid_publications(published, tmp_path, bad):
    store, rid, path = published
    f = path / 'manifest.json'
    doc = read_json(f)
    if bad == 'listing-root':
        folder = path.parent.rename(tmp_path / 'other')
        (tmp_path / 'runs').symlink_to(folder)
    elif bad == 'symlink':
        original = path / 'exogenous.npz'
        outside = original.rename(tmp_path / 'outside.npz')
        original.symlink_to(outside)
        write_json(f, doc)
    else:
        if bad == 'policy':
            doc['policies'][P]['trace'] = doc['config']
        elif bad == 'axis':
            doc['axes']['sat_ids'][0] = '../other'
        elif bad == 'permuted-axis':
            doc['axes']['sat_ids'].reverse()
        else:
            doc['artifacts']['config']['path'] = '../config.json'
        write_json(f, doc)
    assert store.runs() == [] and store.run(rid) is None


def test_shared_case_and_benchmark_exports_verify_offline(tmp_path):
    store = ResultStore(tmp_path)
    root = tmp_path / 'benchmarks' / 'study'
    assert store.benchmarks() == []
    cal = root / 'calibration'
    shutil.copytree(files('paph').joinpath('resources/fixtures/calibration'), cal)
    manifest = cases.execute_case(tiny(), [P, 'risk_aware_mpc'], root / 'cases' / 'one', calibration=cal,
                                  case_id='one', shared_calibration=True)
    second = cases.execute_case(tiny(seed=7), [P, 'risk_aware_mpc'], root / 'cases' / 'two', calibration=cal,
                                case_id='two', shared_calibration=True)
    refs = {k: f'cases/{k}/manifest.json' for k in ('one', 'two')}
    bench = {'schema_version': 2, 'kind': 'benchmark', 'benchmark_id': 'store-test', 'profile': 'smoke',
             'status': 'succeeded', 'expected_case_ids': list(refs), 'case_manifests': refs,
             'case_manifest_hashes': {k: file_hash(root / v) for k, v in refs.items()}, 'summary_artifacts': {}, 'artifacts': {},
             'calibration': 'calibration/manifest.json', **{k: manifest[k] for k in (
                 'selection_hash', 'calibration_hash', 'calibration_manifest_hash')}}
    write_json(root / 'manifest.json', bench)
    summary = summarize_benchmark(root)
    b, = store.benchmarks()
    assert b['cases'][0]['run_id'] == manifest['run_id'] and store.run(manifest['run_id'])['benchmark_id'] == 'store-test'
    assert store.benchmark_summary('store-test')['statistics'] == summary['statistics']
    (cal / 'notes').write_text('private')
    for kind, id in [('run', manifest['run_id']), ('benchmark', 'store-test')]:
        archive, _, _ = store.artifact(kind, id, 'bundle')
        moved = tmp_path / kind
        try:
            with ZipFile(archive) as z:
                assert 'calibration/notes' not in z.namelist() and 'calibration/blocks.npz' in z.namelist()
                assert len(z.namelist()) == len(set(z.namelist()))
                assert ('cases/two/manifest.json' in z.namelist()) == (kind == 'benchmark')
                z.extractall(moved)
            location = moved if kind == 'benchmark' else moved / 'cases' / 'one'
            assert verify(location)['policy_count'] == (4 if kind == 'benchmark' else 2)
        finally:
            archive.unlink()
    # A missing expected case is visible as a failure, not resurrected from
    # a stray directory when the CLI publishes its next summary generation.
    latest = read_json(root / 'manifest.json')
    del latest['case_manifests']['two'], latest['case_manifest_hashes']['two']
    latest['status'] = 'incomplete'
    write_json(root / 'manifest.json', latest)
    summarize_benchmark(root)
    incomplete = store.benchmark_summary('store-test')
    assert incomplete['benchmark']['status'] == 'incomplete'
    assert incomplete['benchmark']['case_count'] == 1 and incomplete['benchmark']['expected_case_count'] == 2
    assert 'two' in incomplete['failures']['case_errors'] and store.run(second['run_id']) is None


def test_incomplete_policies_are_visible(tmp_path, monkeypatch):
    simulate = cases.run_simulation
    calls = 0

    def fails_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ArithmeticError('private local diagnostics')
        return simulate(*args, **kwargs)

    monkeypatch.setattr(cases, 'run_simulation', fails_once)
    doc = cases.execute_case(tiny(), POLICIES, tmp_path / 'runs' / 'mixed')
    store = ResultStore(tmp_path)
    item, = store.runs()
    assert item['status'] == 'incomplete'
    summary = store.summary(doc['run_id'])
    assert summary['policies']['max_visible'] == {'status': 'failed', 'error': 'ArithmeticError'}
    assert summary['policies'][P]['metrics']['delivered_bits'] > 0
    with pytest.raises(ApiError) as err:
        store.trace(item['run_id'], 'max_visible')
    assert err.value.status == 409


@pytest.mark.parametrize('empty', [False, True])
def test_geometry_uses_compact_satellite_axis_and_shared_budget(tmp_path, empty):
    # Slot 1 starts over the antimeridian; slot 0 is never a local candidate.
    cfg = tiny(orbit_dataset_id='synthetic', sites=[{'id': s, 'lat_deg': 0., 'lon_deg': 180.}
                  for s in ('site-01', 'site-02')], resources={'min_elev_deg': 90. if empty else 50.},
               phase_s=5., gateways=[{'id': 'GW-North', 'lat_deg': 0., 'lon_deg': 180.,
                                       'base_terrestrial_ms': 8., 'capacity_bps': 0.}])
    doc = cases.execute_case(cfg, [P], tmp_path / 'runs' / 'geometry')
    store = ResultStore(tmp_path)
    r = store.trace(doc['run_id'], P, max_points=1)
    assert r['buckets'][0]['gateway_util'] == [0, 0] and r['buckets'][0]['goodput_bps'] == [0, 0]
    expected = [] if empty else ['LEO-P00-S01']
    assert doc['axes']['sat_ids'] == expected
    assert [x['id'] for x in r['frame']['satellites']] == expected
    assert [c['sat_id'] for c in r['frame']['candidates']] == expected * 2
