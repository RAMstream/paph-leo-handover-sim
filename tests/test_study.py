from collections import Counter
from copy import deepcopy
from importlib.resources import as_file, files
from pathlib import Path
import shutil

import numpy as np
import pytest

from paph.benchmark.calibrate import (_choose, _observed, calibrate, checked_bundle, paired_phases,
                                     parameter_trials, scoring_window, study_design)
from paph.benchmark.runner import _configs, benchmark, case_specs
from paph.config import scenario_config
from paph.environment.scenario import build_world
from paph.io import read_json
from paph.policies.base import POLICY_IDS, build_selector
from paph.simulation.engine import run_simulation


def test_preregistered_instances_are_paired_and_out_of_sample():
    training = study_design()['calibration']['research']
    validation = paired_phases(training['validation'])
    library = paired_phases(training['library'])
    paper = case_specs('paper')
    scenarios = {'nominal', 'hotspot', 'congestion', 'rain', 'gateway'}
    assert set(training['scenarios']) == scenarios
    assert validation == tuple((101+i, 300*i) for i in range(5))
    assert library == tuple((201+i, 1800+173*i) for i in range(10))
    assert (training['duration_s'], training['score_from_s']) == (600, 300)
    assert {(s.scenario_id, s.seed, s.phase_s) for s in paper} == {
        (scene, 3001+i, 1850+211*i) for i in range(10) for scene in scenarios}
    assert len(paper) == len({s.case_id for s in paper}) == 50
    assert all((s.duration_s, s.terminal_count, set(s.policy_ids)) == (600, 32, set(POLICY_IDS)) for s in paper)
    assert len({s.policy_ids for s in paper}) > 1
    # Order permutations must be independent of process-global RNG consumption.
    assert paper == case_specs('paper')
    assert {x[0] for x in validation}.isdisjoint(x[0] for x in library)
    assert {s.seed for s in paper}.isdisjoint(x[0] for x in validation + library)
    smoke = case_specs('smoke')
    assert len({s.seed for s in smoke}) == 2
    assert all((s.scenario_id, s.terminal_count, s.duration_s, set(s.policy_ids)) ==
               ('tiny', 2, 20, set(POLICY_IDS)) for s in smoke)


def test_tle_uses_prior_orbit_windows_not_synthetic_evaluation_seeds():
    tle = study_design()['calibration']['tle']
    assert paired_phases(tle['prior']) == tuple((i, -1200) for i in range(201, 211))
    assert paired_phases(tle['library']) == tuple((i, -600) for i in range(201, 211))
    cases = case_specs('tle')
    assert {(s.seed, s.phase_s) for s in cases} == {(i, t) for i in range(4001, 4006) for t in (0, 5400)}
    assert len({s.case_id for s in cases}) == 10
    assert all((s.duration_s, s.terminal_count) == (600, 32) for s in cases)


def test_ablations_only_change_the_named_mechanism_after_selection():
    fixtures = files('paph').joinpath('resources', 'fixtures', 'calibration')
    selected = read_json(Path(str(fixtures)) / 'selection.json')
    cases = case_specs('ablation')
    counts = Counter(c.variant for c in cases)
    assert counts == {'reference': 10, 'risk_quantile_0.5': 10, 'fairness_disabled': 10,
                      'mbb_overlap_disabled': 10, 'execution_bbm': 3, 'execution_mbb': 3}
    configs = {}
    for s in cases:
        if s.seed != 3001 or s.scenario_id != 'hotspot':
            continue
        cfg, effective = _configs(s, selected, None, {})
        configs[s.variant] = effective['risk_aware_mpc'].model_dump()
        if s.variant.startswith('execution_'):
            assert set(effective) == set(POLICY_IDS) and s.duration_s == 120
            assert {c.execution.mode for c in effective.values()} == {cfg.execution.mode}
        else:
            assert set(effective) == {'risk_aware_mpc'} and s.duration_s == 300
    for variant, key, value in [('risk_quantile_0.5', 'risk_quantile', 0.5),
                                ('fairness_disabled', 'fairness_enabled', False),
                                ('mbb_overlap_disabled', 'model_mbb_overlap', False)]:
        desired = deepcopy(configs['reference'])
        assert desired['planning'][key] != value
        desired['planning'][key] = value
        assert configs[variant] == desired
    expected = deepcopy(configs['execution_mbb'])
    expected['execution']['mode'] = 'bbm'
    assert expected == configs['execution_bbm']


def test_validation_fits_only_prefix_and_scores_original_suffix():
    cfg = scenario_config('tiny', overrides={'duration_s': 10, 'dt_plan': 1, 'scenario': {
        'start_fraction': 0.4, 'end_fraction': 0.6, 'traffic_multiplier': 2,
        'rain_site_id': 'site-01', 'rain_attenuation_db': 8}})
    world = build_world(cfg)
    split = 5.0
    k = int(split / cfg.dt_sim)
    prefix = _observed(world, 0, k)
    np.testing.assert_array_equal(prefix.load, world.background_load[:k])
    suffix, effective = scoring_window(world, cfg, split)
    assert suffix.geometry.times_s[0] == 0 and suffix.geometry.times_s[-1] == world.geometry.times_s[-1] - split
    for key in ('arrival_rates_bps', 'site_attenuation_db', 'satellite_fault', 'background_load'):
        np.testing.assert_array_equal(getattr(suffix, key), getattr(world, key)[k:])
    np.testing.assert_array_equal(suffix.geometry.feeder_delay_ms, world.geometry.feeder_delay_ms[k:])
    assert suffix.site_attenuation_db[0, 0] == 8 and suffix.site_attenuation_db[2, 0] == 0
    result = run_simulation(build_selector('strongest_signal', effective.selector_config()), suffix, effective)
    assert result.summary['duration_s'] == split
    assert result.summary['generated_bits'] == pytest.approx(world.arrival_rates_bps[k:2*k].sum() * cfg.dt_sim)
    assert result.events[0]['time_s'] == 0


def test_selection_grid_and_tie_break_do_not_use_timing_or_test_data():
    research = study_design()['calibration']['research']
    trials = parameter_trials(research['grid'])
    assert Counter(policy for policy, _ in trials) == dict(zip(POLICY_IDS, [1, 1, 1, 4, 4, 12]))
    configs = [scenario_config(s, overrides={'seed': 101}) for s in ('nominal', 'rain')]
    rows = []
    for policy, params in trials:
        for cfg in configs:
            loss = 0.1 if policy == 'weighted_myopic' else 0.11
            p10 = 0.7 if policy == 'weighted_myopic' else 0.99
            if policy == 'risk_aware_mpc' and params['risk_quantile'] == 0.9:
                p10 += 0.01
            rows.append({'policy_id': policy, 'parameters': params, 'scenario_id': cfg.scenario_id, 'seed': cfg.seed,
                         'summary': {'critical_loss': loss, 'p10_satisfaction': p10}})
    policies, strongest, _ = _choose(list(reversed(rows)), configs, trials)
    assert strongest == 'weighted_myopic'
    assert policies['risk_aware_mpc'] == {'risk_quantile': 0.9, 'horizon_steps': 6, 'candidate_limit': 4}
    assert policies['paph_independent'] == {'horizon_steps': 6, 'candidate_limit': 4}
    with pytest.raises(ValueError, match='Incomplete'):
        _choose(rows[1:], configs, trials)


def test_research_rejects_fixture_missing_or_damaged_calibration(tmp_path):
    fixture = files('paph').joinpath('resources', 'fixtures', 'calibration')
    with as_file(fixture) as source:
        with pytest.raises(ValueError, match='explicit research'):
            benchmark('paper', tmp_path / 'paper')
        with pytest.raises(ValueError, match='Expected research'):
            benchmark('paper', tmp_path / 'paper', calibration=source)
        assert not (tmp_path / 'paper').exists()
        copy = tmp_path / 'altered'
        shutil.copytree(source, copy)
        (copy / 'blocks.npz').write_bytes(b'wrong blocks')
        with pytest.raises(ValueError, match='hash mismatch'):
            checked_bundle(copy, purpose='smoke', dataset_id='fixture')
    with pytest.raises(ValueError, match='frozen dataset'):
        calibrate('tle', tmp_path / 'library')


def test_demo_builds_verifiable_independent_library_without_a_selected_baseline(tmp_path, monkeypatch):
    # Shorten the experiment grid, not the fit implementation or any observed values.
    import importlib
    module = importlib.import_module('paph.benchmark.calibrate')
    design = deepcopy(study_design())
    demo = design['calibration']['demo']
    assert (demo['duration_s'], paired_phases(demo['prior']), paired_phases(demo['library'])) == (120, ((11, 0),), ((12, 0),))
    demo.update(duration_s=12, scenarios=['tiny'], dataset_id='fixture', terminal_count=2)
    monkeypatch.setattr(module, 'study_design', lambda: design)
    def configure(scenario, *, terminal_count, overrides):
        return scenario_config(scenario, terminal_count=terminal_count, overrides={'dt_plan': 1.0, **overrides})
    monkeypatch.setattr(module, 'scenario_config', configure)
    root = tmp_path / 'demo'
    calibrate('demo', root)
    meta, selected = checked_bundle(root, purpose='demo', dataset_id='fixture')
    assert meta['block_count'] == 2 and selected['strongest_baseline'] is None
    assert selected['policies']['risk_aware_mpc'] == {'candidate_limit': 4, 'horizon_steps': 6, 'risk_quantile': 0.9}
    records = read_json(root / 'observations.json')
    assert records['prior'][0]['seed'] == 11 and records['library'][0]['seed'] == 12
    assert records['prior'][0]['load_sha256'] != records['library'][0]['load_sha256']
    with pytest.raises(FileExistsError):
        calibrate('demo', root)


def test_training_freezes_prefix_priors_before_separate_block_fit(tmp_path, monkeypatch):
    import importlib
    module = importlib.import_module('paph.benchmark.calibrate')
    design = deepcopy(study_design())
    design['calibration']['research'].update(
        duration_s=12, score_from_s=6, scenarios=['tiny'], terminal_count=2, dataset_id='fixture',
        validation={'seeds': [101], 'phase_s': 0}, library={'seeds': [201], 'phase_s': 7},
        grid={'horizon_steps': [1], 'candidate_limit': [2], 'risk_quantile': [0.9]},
    )
    monkeypatch.setattr(module, 'study_design', lambda: design)
    def configure(scenario, *, terminal_count, overrides):
        return scenario_config(scenario, terminal_count=terminal_count, overrides={'dt_plan': 1.0, **overrides})
    monkeypatch.setattr(module, 'scenario_config', configure)
    root = tmp_path / 'research'
    calibrate('research', root)
    _, selected = checked_bundle(root, purpose='research', dataset_id='fixture')
    validation = read_json(root / 'validation/metrics.json')
    assert {(r['policy_id'], tuple(r['scored_s'])) for r in validation} == {(p, (6, 12)) for p in POLICY_IDS}
    assert selected['strongest_baseline'] != 'risk_aware_mpc'
    prior = read_json(root / 'validation/predictor.json')['predictor']
    frozen = read_json(root / 'predictor.json')['predictor']
    for field in ('load', 'attenuation_db', 'key'):
        assert prior[field] == frozen[field]
    assert prior['blocks_sha256'] != frozen['blocks_sha256']
    observed = read_json(root / 'observations.json')
    assert [(r['seed'], r['observed_s']) for r in observed['prior']] == [(101, [0, 6])]
    assert [(r['seed'], r['observed_s']) for r in observed['library']] == [(201, [0, 12])]


def test_tle_calibration_transfers_selection_but_not_synthetic_innovations(tmp_path, monkeypatch):
    import importlib
    from paph.environment.tle import freeze_tle
    from paph.io import file_hash
    module = importlib.import_module('paph.benchmark.calibrate')
    design = deepcopy(study_design())
    design['calibration']['research'].update(
        duration_s=12, score_from_s=6, scenarios=['nominal'], terminal_count=1,
        validation={'seeds': [101], 'phase_s': 0}, library={'seeds': [201], 'phase_s': 7},
        grid={'horizon_steps': [1], 'candidate_limit': [1], 'risk_quantile': [0.9]})
    design['calibration']['tle'].update(duration_s=12, terminal_count=1,
        prior={'seeds': [201], 'phase_s': -24}, library={'seeds': [201], 'phase_s': -12})
    monkeypatch.setattr(module, 'study_design', lambda: design)
    def configure(scenario, *, terminal_count, overrides):
        return scenario_config(scenario, terminal_count=terminal_count, overrides={
            'dt_plan': 1., 'horizon_steps': 1, 'sites': [{'id': 'east', 'lat_deg': 39.9042, 'lon_deg': 116.4074}],
            'resources': {'min_elev_deg': 10.}, **overrides})
    monkeypatch.setattr(module, 'scenario_config', configure)
    research, frozen = tmp_path / 'research', tmp_path / 'tle'
    source = Path(__file__).resolve().parents[1] / 'data/fixtures/tle/skyfield.tle'
    orbit = freeze_tle(source, tmp_path / 'orbits', configure('nominal', terminal_count=1, overrides={}))
    calibrate('research', research)
    calibrate('tle', frozen, dataset_path=orbit, selection=research / 'selection.json')
    data_id = read_json(orbit)['dataset_id']
    meta, picked = checked_bundle(frozen, purpose='tle', dataset_id=data_id, dataset_hash=file_hash(orbit))
    selected = read_json(research / 'selection.json')
    assert picked['policies'] == selected['policies'] and picked['strongest_baseline'] == selected['strongest_baseline']
    assert picked['provenance']['source_selection_hash'] == file_hash(research / 'selection.json')
    assert meta['calibration_key'] != read_json(research / 'manifest.json')['calibration_key']
    assert read_json(frozen / 'predictor.json')['predictor']['key']['sat_ids'] == read_json(orbit)['sat_ids']
    observations = read_json(frozen / 'observations.json')
    assert [(r['phase_s'], r['observed_s']) for r in observations['prior']] == [(-24, [0, 12])]
    assert [(r['phase_s'], r['observed_s']) for r in observations['library']] == [(-24, [12, 24])]
    with pytest.raises(ValueError, match='different frozen input'):
        checked_bundle(frozen, purpose='tle', dataset_id=data_id, dataset_hash='0' * 64)
