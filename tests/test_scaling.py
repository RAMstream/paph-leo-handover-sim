import csv

import numpy as np

from paph.benchmark.scaling import _points, _rotation, run_scaling
from paph.config import scenario_config
from paph.environment.scenario import build_world
from paph.io import read_json
from paph.planning.calibration import CalibrationTrace, fit_calibration, save_calibration


def test_single_factor_sweep_balances_rotation_without_repeating_base():
    profile = {'base': {'U': 2, 'H': 2, 'K': 2},
               'factors': {'U': [1, 2, 3], 'H': [2, 4], 'K': [1, 2]}}
    points = _points(profile)
    assert set(points) == {(2, 2, 2), (1, 2, 2), (3, 2, 2), (2, 4, 2), (2, 2, 1)}
    assert len(points) == len(set(points))
    schedule = list(_rotation(points, len(points)))
    for i in range(len(points)):
        assert {p for r, _, p in schedule if r == i} == set(points)
        assert {p for _, slot, p in schedule if slot == i} == set(points)


def test_frozen_decision_allocates_real_traffic_and_reports_only_measured_samples(tmp_path):
    # Train a separate tiny calibration on an actual world, then measure a different
    # seed after its first connection has settled. Never replace the timer or solver.
    training = scenario_config('tiny', overrides={'seed': 12})
    world = build_world(training)
    geo = world.geometry
    trace = CalibrationTrace(geo.full_sat_ids, geo.site_ids, world.background_load, world.site_attenuation_db)
    package = tmp_path / 'calibration'
    hashes = save_calibration(fit_calibration(geo, training, [trace]), package)
    profile = {'scenario_id': 'tiny', 'seed': 3001, 'phase_s': 0., 'snapshot_tick': 10,
               'base': {'U': 1, 'H': 1, 'K': 1}, 'factors': {'U': [1], 'H': [1], 'K': [1]},
               'warmup': 1, 'samples': 2, 'risk_quantile': 0.9}
    result = run_scaling(tmp_path, package, profile)
    assert read_json(tmp_path / 'scaling.json') == result
    assert result['calibration_hash'] == hashes['predictor.json']
    (config,) = result['configs']
    assert config['active_ues'] == 1
    with (tmp_path / result['samples_file']).open(newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert [(r['kind'], r['sample_index']) for r in rows] == [('warmup', '0'), ('sample', '0'), ('sample', '1')]
    for key in ('scheduled_critical_bits', 'scheduled_normal_bits'):
        assert len({r[key] for r in rows}) == 1  # frozen queues and same execution frontier on every repeat
        assert float(rows[0][key]) > 0
    for row in rows:
        assert row['proposal_count'] == '1' and row['solver_stages'] == '3'
        assert float(row['decision_ms']) >= sum(float(row[k]) for k in (
            'prediction_ms', 'path_generation_ms', 'solve_ms', 'admission_schedule_ms'))
    assert set(config['phases_ms']) == {'prediction_ms', 'path_generation_ms', 'solve_ms',
                                        'admission_schedule_ms', 'decision_ms'}
    for phase, stats in config['phases_ms'].items():
        values = [float(row[phase]) for row in rows if row['kind'] == 'sample']
        assert min(values) > 0 and stats['n'] == 2
        np.testing.assert_allclose([stats['median'], stats['p95'], stats['p99'], stats['max']],
                                   np.percentile(values, [50, 95, 99, 100]))
    memory = config['memory']
    assert memory['snapshot_id'] == config['snapshot_id']
    assert 0 < memory['baseline_rss_kib'] <= memory['peak_rss_kib']
    assert memory['incremental_peak_kib'] == memory['peak_rss_kib'] - memory['baseline_rss_kib']
