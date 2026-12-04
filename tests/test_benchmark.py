import csv

import numpy as np
import pytest

from paph.benchmark.runner import case_specs
from paph.benchmark.statistics import paired_bootstrap, summarize_benchmark
from paph.io import file_hash, member, read_json, write_json


NEW, BASE = 'risk_aware_mpc', 'strongest_signal'


def test_paired_bootstrap_matches_seeded_percentile_and_resampled_denominator():
    x, b = np.array([2., 3., 9., 11.]), np.array([1., 2., 7., 8.])
    draws = np.random.default_rng(20261202).integers(4, size=(10_000, 4))
    differences = (x - b)[draws].mean(axis=1)
    actual = paired_bootstrap(x, b)
    assert actual['absolute_diff'] == 1.75
    assert actual['relative_diff'] == pytest.approx(1.75 / 4.5)
    np.testing.assert_allclose(actual['absolute_ci'], np.percentile(differences, [2.5, 97.5]))
    np.testing.assert_allclose(actual['relative_ci'], np.percentile(differences / b[draws].mean(axis=1), [2.5, 97.5]))
    assert actual['relative_ci'][0] > 0
    assert paired_bootstrap(b, b)['absolute_ci'] == [0., 0.]
    assert paired_bootstrap([1.], [0.])['relative_diff'] is None
    # Some bootstrap draws have a zero denominator; do not trim their distribution.
    mixed = paired_bootstrap([1., 2.], [0., 1.])
    assert mixed['relative_diff'] == 2. and mixed['relative_ci'] is None
    with pytest.raises(ValueError):
        paired_bootstrap([float('nan')], [1.])


def _bundle(root, specs, *, profile='paper', registered=False, missing=None, failed=None, bad_timing=None, nonfinite=None):
    cal = root / 'calibration'
    cal.mkdir()
    write_json(cal / 'selection.json', {'strongest_baseline': BASE if profile != 'smoke' else None})
    registry = dict(kind='benchmark', schema_version=2, profile=profile, benchmark_id='paired-test',
                    selection_hash=file_hash(cal / 'selection.json'), calibration_hash='test-prior', status='incomplete',
                    expected_case_ids=[], case_design={}, case_manifests={}, case_manifest_hashes={})
    frozen = {(s.scenario_id, s.seed, s.variant): s for s in case_specs('paper')} if registered else {}
    for scenario, seed, variant, arms in specs:
        cid = f'{variant}-{scenario}-{seed}'
        design = dict(scenario_id=scenario, seed=seed, variant=variant, terminal_count=2, policy_ids=list(arms))
        if registered:
            entry = frozen[scenario, seed, variant]
            cid, design = entry.case_id, entry.design()
        registry['expected_case_ids'].append(cid)
        registry['case_design'][cid] = design
        if cid == missing:
            continue
        here = root / 'cases' / cid
        here.mkdir(parents=True)
        run = dict(**design, kind='run', schema_version=2, case_id=cid, status='succeeded', policies={}, artifacts={},
                   selection_hash=registry['selection_hash'], calibration_hash=registry['calibration_hash'], config='config.json')
        write_json(here / 'config.json', {'planning': {'budget_mode': 'research'}})
        run['artifacts']['config'] = {'path': 'config.json', 'sha256': file_hash(here / 'config.json')}
        for p, (satisfaction, latency, timings) in arms.items():
            key = (cid, p)
            if key == failed:
                run['policies'][p] = {'status': 'failed', 'error': 'SimulationError'}
                run['status'] = 'incomplete'
                continue
            policy = here / 'policies' / p
            policy.mkdir(parents=True)
            summary = dict(p10_satisfaction=satisfaction, critical_loss=0.0 if p == NEW else 0.01,
                           goodput_bps=110 if p == NEW else 100, p95_one_way_delay_ms=latency,
                           decision_count=len(timings), predicted_joint_capacity_violation_rate=0.125 if p == NEW else None,
                           physical_path_loss_count=2, observed_load_upper_coverage=0.94 if p == NEW else None)
            write_json(policy / 'summary.json', summary)
            if nonfinite == key:
                (policy / 'summary.json').write_text('{"p10_satisfaction": 1e999}', encoding='utf-8')
            with (policy / 'timing.csv').open('w', newline='', encoding='utf-8') as stream:
                writer = csv.writer(stream)
                writer.writerow(['prediction_ms', 'selection_ms'])
                for seconds in timings:
                    writer.writerow([100., 'inf' if key == bad_timing else seconds * 1000. - 100.])
            outcome = {'status': 'succeeded'}
            for kind, filename in [('timing', 'timing.csv'), ('summary', 'summary.json')]:
                path = policy / filename
                rel = path.relative_to(here).as_posix()
                outcome[kind] = rel
                run['artifacts'][f'{kind}:{p}'] = {'path': rel, 'sha256': file_hash(path)}
            run['policies'][p] = outcome
        path = here / 'manifest.json'
        write_json(path, run)
        registry['case_manifests'][cid] = path.relative_to(root).as_posix()
        registry['case_manifest_hashes'][cid] = file_hash(path)
    write_json(root / 'manifest.json', registry)


def _matrix():
    # Within-scenario changes vary by seed; each seed's equal-scenario mean change is 1/8.
    for site in ('a', 'b'):
        for seed in range(3):
            delta = [0., 0.125, 0.25][seed]
            delta = delta if site == 'a' else 0.25 - delta
            yield site, seed, 'main', {NEW: (0.25 + delta, 20., [1.]), BASE: (0.25, 21., [800.])}


def _stat(summary, metric, *, scope='overall', scenario=None, variant='main', policy=NEW):
    return next(r for r in summary['statistics'] if (r['metric'], r['scope'], r['scenario_id'], r['variant'], r['policy_id'])
                == (metric, scope, scenario, variant, policy))


def test_equal_scenario_weights_one_replicate_per_seed_and_reproducible_publication(tmp_path):
    _bundle(tmp_path, _matrix())
    report = summarize_benchmark(tmp_path)
    p10 = _stat(report, 'p10_satisfaction')
    assert (p10['n'], p10['matched_seeds'], p10['absolute_ci']) == (3, [0, 1, 2], [0.125, 0.125])
    assert p10['relative_ci'] == [0.5, 0.5]
    assert _stat(report, 'p10_satisfaction', scope='scenario', scenario='a')['absolute_ci'][0] == 0.
    # All listed cases succeeded, but relabelling a reduced matrix 'paper' cannot pass a gate.
    assert report['status'] == 'incomplete' and report['gates']['registered_design_matches'] is False
    assert report['gates']['planning_p95_s'] == 1. and report['gates']['planning_decision_count'] == 6
    assert report['gates']['critical_continuity_improved'] is None
    evidence = next(r for r in report['rows'] if r['policy_id'] == NEW)
    assert (evidence['physical_path_loss_count'], evidence['predicted_joint_capacity_violation_rate'],
            evidence['observed_load_upper_coverage'], evidence['observed_rate_lower_coverage']) == (2, 0.125, 0.94, None)
    manifest = read_json(tmp_path / 'manifest.json')
    for key, entry in manifest['summary_artifacts'].items():
        path = member(tmp_path, entry['path'])
        assert file_hash(path) == entry['sha256']
        if key == 'paired_figure':
            assert path.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    with (tmp_path / 'statistics.csv').open() as stream:
        loss = next(r for r in csv.DictReader(stream) if r['metric'] == 'critical_loss' and r['scope'] == 'overall')
    assert float(loss['absolute_diff']) < 0 and float(loss['relative_diff']) == -1.
    assert summarize_benchmark(tmp_path) == report
    assert read_json(tmp_path / 'manifest.json') == manifest


def test_incomplete_report_counts_failed_pairs_missing_cases_timing_and_nonfinite_summaries(tmp_path):
    _bundle(tmp_path, _matrix(), missing='main-a-0', failed=('main-b-1', BASE), bad_timing=('main-a-2', NEW),
            nonfinite=('main-b-0', NEW))
    report = summarize_benchmark(tmp_path)
    failures = report['failures']
    assert (failures['cases'], failures['policies'], failures['timings']) == (4, 4, 1)
    assert failures['by_case']['main-a-2']['timings'] == 1
    assert report['status'] == 'incomplete' and report['gates']['status'] == 'indeterminate'
    assert all(c['status'] == 'indeterminate' for c in report['gates']['criteria'].values())
    loss = _stat(report, 'critical_loss')
    assert (loss['n'], loss['expected_n'], loss['failed_pairs'], loss['failed_case_pairs']) == (1, 3, 2, 3)
    assert loss['matched_seeds'] == [2]  # successful service metrics still available, not a gate claim
    assert report['gates']['critical_continuity_improved'] is None


@pytest.mark.parametrize('null_slow', [False, True])
def test_registered_gates_missing_latency_and_strict_planning_deadline(tmp_path, null_slow):
    def records():
        for spec in case_specs('paper'):
            arms = {p: (0.25, 21., [8.]) for p in spec.policy_ids}
            delay = None if null_slow and spec.scenario_id == 'hotspot' and spec.seed == 3001 else 20.
            arms[NEW] = (0.50, delay, [5. if null_slow else 1.])
            yield spec.scenario_id, spec.seed, spec.variant, arms

    _bundle(tmp_path, records(), registered=True)
    report = summarize_benchmark(tmp_path)
    assert report['status'] == 'succeeded' and report['gates']['registered_design_matches'] is True
    latency = _stat(report, 'p95_one_way_delay_ms')
    criteria = report['gates']['criteria']
    if null_slow:
        assert (latency['n'], latency['undefined_pairs']) == (9, 1)
        assert criteria['p95_one_way_delay_ms']['status'] == 'indeterminate'
        assert criteria['planning_p95_s']['status'] == 'failed'
        assert report['gates']['status'] != 'passed'
    else:
        assert latency['n'] == 10 and report['gates']['status'] == 'passed'
        assert report['gates']['critical_continuity_improved'] is True


def test_p95_pools_decisions_not_the_case_p95_values(tmp_path):
    specs = [('s', 1, 'main', {NEW: (0.5, 20, [1.] * 40), BASE: (0.25, 20, [8.])}),
             ('s', 2, 'main', {NEW: (0.5, 20, [11.]), BASE: (0.25, 20, [8.])})]
    _bundle(tmp_path, specs, profile='smoke')
    report = summarize_benchmark(tmp_path)
    assert report['gates']['planning_p95_s'] == 1.
    assert report['gates']['status'] == 'not_applicable'


def test_ablation_and_execution_differences_keep_variant_and_policy_identity(tmp_path):
    data = lambda x: (x, 20., [1.])
    specs = [('hot', 1, 'reference', {NEW: data(0.75)}), ('hot', 1, 'fairness_disabled', {NEW: data(0.25)}),
             ('hot', 1, 'execution_bbm', {NEW: data(0.25), BASE: data(0.5)}),
             ('hot', 1, 'execution_mbb', {NEW: data(0.75), BASE: data(0.25)})]
    _bundle(tmp_path, specs, profile='ablation')
    report = summarize_benchmark(tmp_path)
    disabled = _stat(report, 'p10_satisfaction', variant='fairness_disabled')
    assert (disabled['baseline_variant'], disabled['absolute_diff']) == ('reference', -0.5)
    execution = [_stat(report, 'p10_satisfaction', variant='execution_mbb', policy=p) for p in (NEW, BASE)]
    assert [(r['baseline_variant'], r['absolute_diff']) for r in execution] == [('execution_bbm', 0.5), ('execution_bbm', -0.25)]
    assert report['gates']['status'] == 'not_applicable'
