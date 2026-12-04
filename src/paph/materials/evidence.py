"""Strict publication reader shared by the manuscript and editable presentation.

Hash raw inputs and outputs, but do not solve, decompress trajectories, bootstrap again,
or repair a publication in place. Numerical replay is a separate CLI operation.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from math import isclose, isfinite
from pathlib import Path
import re
from statistics import fmean, quantiles
import sys

from PIL import Image

from paph.benchmark.calibrate import checked_bundle, paired_phases, parameter_trials, study_design
from paph.benchmark.runner import _configs, case_specs
from paph.benchmark.scaling import _statistics as scaling_statistics
from paph.benchmark.statistics import _comparisons, _DESCRIPTIVE, _gates, _METRICS, _observations
from paph.environment.tle import load_dataset
from paph.io import canonical, file_hash, fingerprint, member, read_json


PROFILES = ('paper', 'ablation', 'scaling', 'tle')
_NEW = 'risk_aware_mpc'
_PAPERS = ('preho', 'park', 'capacity', 'mcs')
_SHA = re.compile('[0-9a-f]{64}')
_BINDINGS = ('code_hash', 'dependency_hash', 'selection_hash', 'calibration_hash', 'calibration_manifest_hash')


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _checked(root, entry):
    path = member(root, entry['path'])
    _require(file_hash(path) == entry['sha256'], f"SHA-256 mismatch: {entry['path']}")
    return path


def _artifacts(root, manifest, required):
    entries = manifest['artifacts']
    _require(set(required) <= entries.keys(), 'Missing required publication artifacts')
    _require(len({e['path'] for e in entries.values()}) == len(entries), 'Duplicate artifact path')
    return {k: _checked(root, v) for k, v in entries.items()}


def _provenance(m, reference=None):
    _require(all(isinstance(m.get(k), str) and _SHA.fullmatch(m[k]) for k in ('code_hash', 'dependency_hash')),
             'Missing numerical provenance fingerprint')
    _require(m['dependencies'] and fingerprint(m['dependencies']) == m['dependency_hash'], 'Dependency hash mismatch')
    if reference is not None:
        _require(all(m[k] == reference[k] for k in ('code_hash', 'dependency_hash')), 'Mixed numerical provenance')


def _validation_rows(path, scores, plan):
    phases = dict(paired_phases(plan['validation']))
    cases = {(s, seed) for s in plan['scenarios'] for seed in phases}
    trials = {(r['policy_id'], tuple(sorted(r['parameters'].items()))): {} for r in scores}
    for r in read_json(path):
        case = r['scenario_id'], r['seed']
        key = r['policy_id'], tuple(sorted(r['parameters'].items()))
        _require(case in cases and key in trials and case not in trials[key] and phases[r['seed']] == r['phase_s']
                 and r['scored_s'] == [plan['score_from_s'], plan['duration_s']], 'Wrong case or window in validation metrics')
        trials[key][case] = r['summary']['critical_loss'], r['summary']['p10_satisfaction']
    for r in scores:
        group = trials[r['policy_id'], tuple(sorted(r['parameters'].items()))]
        _require(group.keys() == cases, 'Incomplete validation observations for candidate')
        for i, metric in enumerate(('critical_loss', 'p10_satisfaction')):
            mean = fmean(fmean(group[s, seed][i] for seed in phases) for s in plan['scenarios'])
            _require(isclose(mean, r[metric], rel_tol=1e-12, abs_tol=1e-14), 'Validation selection score differs from raw data')


def _calibration(root, m, purpose):
    path = member(root, m['calibration'])
    _require(m['calibration'] == 'calibration/manifest.json' and file_hash(path) == m['calibration_manifest_hash'],
             'Calibration manifest not bound to publication')
    dataset = m['dataset_id'] if purpose == 'tle' else 'synthetic'
    meta, selected = checked_bundle(path.parent, purpose=purpose, dataset_id=dataset,
                                     dataset_hash=m.get('dataset_manifest_hash'))
    plan = study_design()['calibration'][purpose]
    _require(m['dataset_id'] == dataset and meta['profile'] == plan and meta['profile_hash'] == fingerprint(plan)
             and selected['provenance']['profile_hash'] == meta['profile_hash']
             and selected['provenance']['code_hash'] == meta['code_hash']
             and meta['block_count'] > 0, 'Calibration does not match registered study')
    _require(all(m[k] == meta[k] for k in ('selection_hash', 'calibration_hash'))
             and selected['strongest_baseline'] == m['strongest_baseline'], 'Frozen selection binding mismatch')
    _provenance(meta, m)
    entries = meta['artifacts']
    records = read_json(member(path.parent, entries['observations']['path']))
    duration = plan['duration_s']
    for kind in ('prior', 'library'):
        if purpose == 'research':
            schedule = plan['validation' if kind == 'prior' else 'library']
            window = [0, plan['score_from_s'] if kind == 'prior' else duration]
        else:
            # Both slices were taken from the same continuous 1200 s realization.
            schedule = plan['prior']
            window = [0, duration] if kind == 'prior' else [duration, 2 * duration]
        expected = {(s, i, t) for s in plan['scenarios'] for i, t in paired_phases(schedule)}
        rows = records[kind]
        _require(len(rows) == len(expected) and {(r['scenario_id'], r['seed'], r['phase_s']) for r in rows} == expected
                 and all(r['observed_s'] == window and r['ticks'] > 0 for r in rows), 'Wrong calibration split')
    if purpose == 'research':
        _require({'validation_metrics', 'validation_scores', 'validation_blocks', 'validation_predictor'} <= entries.keys()
                 and selected['provenance']['validation_metrics_hash'] == entries['validation_metrics']['sha256'],
                 'Missing recorded model selection evidence')
        scores = read_json(member(path.parent, entries['validation_scores']['path']))
        trials = parameter_trials(plan['grid'])
        _require([(r['policy_id'], r['parameters']) for r in scores] == list(trials), 'Wrong validation search grid')
        if m['profile'] == 'paper':  # The other synthetic profiles bind byte-identical calibration artifacts.
            _validation_rows(member(path.parent, entries['validation_metrics']['path']), scores, plan)
        best = {}
        for r in scores:
            key = r['policy_id']
            objective = (r['critical_loss'], -r['p10_satisfaction'])
            if key not in best or objective < best[key][0]:
                best[key] = objective, r['parameters']
        winner = min((p for p in best if p != _NEW), key=lambda p: best[p][0])
        _require(selected['policies'] == {p: v[1] for p, v in best.items()} and winner == selected['strongest_baseline'],
                 'Frozen selection disagrees with validation scores')
    return selected


def _published_runs(root, m, specs, selection):
    design = {s.case_id: s.design() for s in specs}
    _require(m['case_design'] == design and m['expected_case_ids'] == list(design)
             and m['case_manifests'].keys() == design.keys() == m['case_manifest_hashes'].keys(),
             'Incomplete or changed registered case matrix')
    raw_rows, frozen, planning = {}, None, []
    for spec in specs:
        cid = spec.case_id
        rel = m['case_manifests'][cid]
        _require(rel == f'cases/{cid}/manifest.json', 'Invalid registered case location')
        path = _checked(root, {'path': rel, 'sha256': m['case_manifest_hashes'][cid]})
        run = read_json(path)
        _require((run['schema_version'], run['kind'], run['status'], run['case_id'], run['calibration_scope']) ==
                 (2, 'run', 'succeeded', cid, 'benchmark') and run['policy_ids'] == list(spec.policy_ids)
                 and set(run['policies']) == set(spec.policy_ids) and run['orbit_dataset_id'] == m['dataset_id']
                 and (run['seed'], run['scenario_id'], run['terminal_count']) == (spec.seed, spec.scenario_id, spec.terminal_count)
                 and all(run[k] == m[k] for k in _BINDINGS), f'Case does not match design or provenance: {cid}')
        _provenance(run, m)
        files = _artifacts(path.parent, run, {'config', 'exogenous'})
        _require(all(run[k] == run['artifacts'][k]['path'] for k in ('config', 'exogenous')), 'Unbound run input')
        dataset = None
        if m['profile'] == 'tle':
            dataset = files['dataset_manifest']
            _require(run['artifacts']['dataset_manifest']['sha256'] == m['dataset_manifest_hash'], 'Mixed TLE inputs')
            if frozen is None:
                frozen, _ = load_dataset(dataset, m['dataset_id'])
            for key in ('raw', 'selected'):
                e = frozen['artifacts'][key]
                _require(run['artifacts']['dataset:' + key] == {'path': f'dataset/{e["path"]}', 'sha256': e['sha256']},
                         'Frozen input not bound to raw and selected files')
            _require(run['axes']['full_sat_ids'] == frozen['sat_ids'], 'Case uses a different NORAD axis')
        cfg, configs = _configs(spec, selection, dataset, m)
        def serialized(c):
            data = c.model_dump(mode='json')
            if dataset is not None:
                data['constellation']['dataset_path'] = run['artifacts']['dataset_manifest']['path']
            return data
        _require(read_json(files['config']) == serialized(cfg), f'Resolved world differs from registered design: {cid}')
        overrides = {}
        if 'policy_configs' in run:
            _require(run['policy_configs'] == run['artifacts']['policy_configs']['path'], 'Unbound policy configuration')
            overrides = read_json(files['policy_configs'])
        _require(overrides == {p: serialized(c) for p, c in configs.items() if cfg != c},
                 f'Policy parameters differ from frozen selection or ablation: {cid}')
        for p, result in run['policies'].items():
            _require(result['status'] == 'succeeded' and all(
                result[key] == run['artifacts'][key + ':' + p]['path'] for key in ('trace', 'summary', 'timing', 'events')),
                f'Missing successful raw policy result: {cid}/{p}')
            raw_rows[cid, p] = read_json(files['summary:' + p]), f'cases/{cid}/{result["summary"]}'
            if p == _NEW:
                samples = _observations(files['timing:' + p])
                _require(len(samples) == raw_rows[cid, p][0]['decision_count'], 'Raw decision timing count mismatch')
                planning.extend(samples)
    return raw_rows, frozen, planning


def _check_statistics(summary, rows, strongest):
    groups = defaultdict(dict)
    for row in rows:
        groups[row['variant'], row['policy_id']][row['scenario_id'], row['seed']] = row
    reported = {(r['variant'], r['policy_id'], r['baseline_variant'], r['baseline_id'], r['scope'], r['scenario_id'], r['metric']): r
                for r in summary['statistics']}
    _require(len(reported) == len(summary['statistics']), 'Duplicate paired contrast')
    for a, b in _comparisons(groups, summary['profile'], strongest):
        left, right = groups[a], groups[b]
        _require(left.keys() == right.keys(), 'Comparison arms do not have matching exogenous cases')
        scenes = sorted({s for s, _ in left})
        for scene in [None, *scenes]:
            requested = [scene] if scene else scenes
            seeds = sorted({i for s, i in left if s in requested})
            for metric in _METRICS:
                r = reported.pop((*a, *b, 'scenario' if scene else 'overall', scene, metric), None)
                _require(r is not None, 'Missing registered paired contrast')
                matched = [i for i in seeds if all(arm[s, i][metric] is not None for s in requested for arm in (left, right))]
                _require(r['matched_seeds'] == matched and r['n'] == len(matched) and r['expected_n'] == len(seeds)
                         and r['undefined_pairs'] == len(seeds) - len(matched) and r['failed_pairs'] == r['failed_case_pairs'] == 0,
                         'Paired interval count does not match raw measurements')
                if not matched:
                    _require(all(r[k] is None for k in ('new_mean', 'baseline_mean', 'absolute_diff', 'absolute_ci',
                                                         'relative_diff', 'relative_ci')), 'Defined interval for empty pairs')
                    continue
                x, y = (fmean(fmean(arm[s, i][metric] for s in requested) for i in matched) for arm in (left, right))
                diff = fmean(fmean(left[s, i][metric] for s in requested) - fmean(right[s, i][metric] for s in requested)
                             for i in matched)
                _require(all(isclose(actual, wanted, rel_tol=1e-10, abs_tol=1e-10) for actual, wanted in
                             ((r['new_mean'], x), (r['baseline_mean'], y), (r['absolute_diff'], diff)))
                         and (r['relative_diff'] is None if y == 0 else isclose(r['relative_diff'], diff / y, abs_tol=1e-10))
                         and (y != 0 or r['relative_ci'] is None), 'Paired estimates disagree with raw means')
                for ci in (r['absolute_ci'], r['relative_ci']):
                    _require(ci is None or (len(ci) == 2 and ci[0] <= ci[1]), 'Invalid percentile interval')
                _require(r['absolute_ci'] is not None, 'Missing absolute paired interval')
    _require(not reported, 'Unregistered paired comparison')


def _check_gates(summary, planning):
    # The one gate not determined by paired rows uses pooled individual decisions,
    # never the mean (or a percentile) of per-case percentiles.
    expected = _gates(summary['profile'], summary['status'], summary['strongest_baseline'],
                      summary['statistics'], planning, research_budget=True)
    expected['registered_design_matches'] = True if summary['profile'] == 'paper' else None
    _require(summary['gates'] == expected, 'Gate verdict disagrees with registered paired bounds or raw planning times')


def _check_summary(m, summary, raw_rows, planning):
    _require((summary['schema_version'], summary['status'], summary['benchmark_id'], summary['profile'], summary['strongest_baseline']) ==
             (2, 'succeeded', m['benchmark_id'], m['profile'], m['strongest_baseline']), 'Unbound or incomplete benchmark summary')
    failures = summary['failures']
    _require(not any(failures.values()), 'Cannot report incomplete cases or timings')
    bootstrap = summary['bootstrap']
    _require((bootstrap['resamples'], bootstrap['seed'], bootstrap['confidence']) == (10000, 20261202, 0.95), 'Changed bootstrap design')
    for r in summary['rows']:
        key = r['case_id'], r['policy_id']
        _require(key in raw_rows, 'Unregistered or duplicate policy summary')
        raw, rel = raw_rows.pop(key)
        spec = m['case_design'][r['case_id']]
        _require(r['status'] == r['timing_status'] == 'succeeded' and r['summary'] == rel
                 and all(r[k] == spec[k] for k in ('seed', 'scenario_id', 'terminal_count', 'variant'))
                 and all(r[k] == raw[k] for k in (*_METRICS, *_DESCRIPTIVE, 'no_service', 'solver_stage_status_counts',
                                                    'critical_outage_by_cause_ue_s')), 'Published row disagrees with raw policy summary')
    _require(not raw_rows, 'Missing observations in summary')
    _check_statistics(summary, summary['rows'], m['strongest_baseline'])
    _check_gates(summary, planning)


def _check_scaling(m, data, files, selected):
    plan = m['profile_config']
    expected_profile = plan | {'risk_quantile': selected['policies'][_NEW]['risk_quantile']}
    _require(data['profile'] == expected_profile and data['policy_id'] == _NEW and data['calibration_hash'] == m['calibration_hash']
             and data['samples_file'] == m['summary_artifacts']['scaling_samples']['path'], 'Unbound scaling study')
    base = plan['base']
    points = {tuple((base | {axis: v})[k] for k in 'UHK') for axis, values in plan['factors'].items() for v in values}
    phases = {'prediction_ms', 'path_generation_ms', 'solve_ms', 'admission_schedule_ms', 'decision_ms'}
    expected = set()
    for cfg in data['configs']:
        p = tuple(cfg[k] for k in 'UHK')
        _require(p in points and cfg['config_id'] == 'U%d-H%d-K%d' % p, 'Unexpected or duplicate scaling configuration')
        points.remove(p)
        _require(set(cfg['phases_ms']) == phases and all(0 <= v['median'] <= v['p95'] <= v['p99'] <= v['max'] and
                 v['n'] == plan['samples'] for v in cfg['phases_ms'].values()), 'Invalid timing samples or units')
        mem = cfg['memory']
        _require(mem['snapshot_id'] == cfg['snapshot_id'] and mem['baseline_rss_kib'] > 0 and
                 mem['peak_rss_kib'] - mem['baseline_rss_kib'] == mem['incremental_peak_kib'] >= 0, 'Invalid RSS measurement')
        for kind, count in [('warmup', plan['warmup']), ('sample', plan['samples'])]:
            expected.update((cfg['config_id'], kind, i) for i in range(count))
    _require(not points, 'Missing scaling configurations')
    samples = defaultdict(list)
    with files['scaling_samples'].open(newline='', encoding='utf-8') as stream:
        for row in csv.DictReader(stream):
            key = row['config_id'], row['kind'], int(row['sample_index'])
            values = {k: float(row[k]) for k in phases}
            _require(key in expected and all(isfinite(t) and t >= 0 for t in values.values()), 'Invalid raw scaling sample')
            if row['kind'] == 'sample':
                for k, value in values.items():
                    samples[row['config_id'], k].append(value)
            expected.remove(key)
    _require(not expected, 'Missing raw scaling samples')
    for cfg in data['configs']:
        for k, metrics in cfg['phases_ms'].items():
            _require(scaling_statistics(samples[cfg['config_id'], k]) == metrics, 'Scaling percentiles do not match raw samples')


def _archive_reference_receipt(project, paper):
    """Nondistributable originals are omitted only from a recorded delivery, not an ordinary checkout."""
    rights_path, manifest_path = 'references/RIGHTS.txt', 'references/manifest.json'
    _require(paper['redistributable'] is False and paper['id'] in {'preho', 'park', 'capacity'}
             and paper['path'] == f"artifacts/reference-originals/{paper['arxiv_id']}.pdf"
             and _SHA.fullmatch(paper['sha256']) and paper['retrieved_utc'], 'Missing reference original without provenance')
    checks = {}
    with member(project, 'SHA256SUMS').open(encoding='utf-8') as stream:
        for line in stream:
            m = re.fullmatch(r'([0-9a-f]{64}) [ *](?:\./)?([^\n]+)\n?', line)
            if m and m[2] in (rights_path, manifest_path):
                _require(m[2] not in checks, 'Duplicate archive reference receipt')
                checks[m[2]] = m[1]
    _require(checks == {k: file_hash(member(project, k)) for k in (rights_path, manifest_path)},
             'Archive does not authenticate reference metadata and rights statement')
    rights = member(project, rights_path).read_text(encoding='utf-8')
    _require('仅供本机阅读的原文' in rights and paper['arxiv_id'] in rights, 'No redistribution exclusion for this paper')


def _references(project):
    refs = read_json(member(project, 'references/manifest.json'))
    member(project, 'references/papers.bib')
    papers = {r['id']: r for r in refs['papers']}
    _require(refs['schema_version'] == 1 and set(papers) == set(_PAPERS) and len(refs['papers']) == len(papers),
             'Missing or duplicate reference entries')
    for p in papers.values():
        _require(all(p[k] for k in ('authors', 'title', 'year', 'version', 'publication', 'url', 'landing_url', 'license', 'section', 'method')),
                 'Missing bibliographic provenance')
        if p['status'] == 'available':
            try:
                original = _checked(project, p)
            except FileNotFoundError:
                _archive_reference_receipt(project, p)
                p['original_verification'] = 'source_workspace_receipt'
            else:
                with original.open('rb') as stream:
                    _require(stream.read(5) == b'%PDF-' and p['retrieved_utc'], 'Original is not a recorded PDF')
                p['original_verification'] = 'local_sha256'
        else:
            _require(p['status'] == 'unavailable' and p['path'] is None and p['sha256'] is None,
                     'Invalid unavailable reference record')
    return [papers[key] for key in _PAPERS]


def _ui(ui_dir, benchmarks):
    ui = read_json(member(ui_dir, 'manifest.json'))
    _require(ui['schema_version'] == 1 and {'replay_1440', 'replay_1280', 'overview', 'benchmark'} <= ui['images'].keys(),
             'Missing real UI views')
    for name, e in ui['images'].items():
        path = _checked(ui_dir, e)
        with Image.open(path) as img:
            _require(img.format == 'PNG' and img.size == (e['width'], e['height']) and
                     img.size == {'replay_1440': (1440, 900), 'replay_1280': (1280, 720)}.get(name, img.size),
                     'Screenshot dimensions do not match capture manifest')
            img.verify()
    store = benchmarks.parent
    captures = [('benchmark', ui), ('run', ui)]
    for image in ui['images'].values():
        if 'run_id' in image and image['run_id'] != ui['run_id']:
            captures.append(('run', {'policy_id': ui['policy_id'], **image}))
    for role, capture in captures:
        field = role + '_manifest'
        if field in capture:
            paths = [member(store, capture[field])]
        else:
            paths = (p for p in (store / ('runs' if role == 'run' else benchmarks.name)).glob('*/manifest.json')
                     if not p.parent.name.startswith('.'))
        hits = [path for path in paths if read_json(path).get(role + '_id') == capture[role + '_id']]
        _require(len(hits) == 1, f'UI {role} ID not bound to a published manifest')
        path = member(store, hits[0].relative_to(store).as_posix())
        doc = read_json(path)
        _require((doc['schema_version'], doc['kind'], doc['status']) == (2, role, 'succeeded'), 'UI shows an incomplete result')
        if field + '_sha256' in capture:
            _require(file_hash(path) == capture[field + '_sha256'], f'UI {role} manifest hash mismatch')
        if role == 'run':
            p = capture['policy_id']
            _require(p in doc['policy_ids'] and doc['policies'][p]['status'] == 'succeeded', 'UI policy not recorded in run')
            _artifacts(path.parent, doc, {'config', 'exogenous', 'events:' + p, 'trace:' + p, 'summary:' + p})
        else:
            key = 'scaling' if doc['profile'] == 'scaling' else 'summary'
            entry = doc['summary_artifacts'][key]
            _require(doc['artifacts'][key] == entry, 'UI benchmark summary binding mismatch')
            _checked(path.parent, entry)
    return ui


def _timing_followup(specification, project, benchmarks, original):
    """Summarize a complete timing rerun and its comparable laptop checkpoints."""
    spec = read_json(specification)
    cloud_path = _checked(project, spec['cloud_manifest'])
    laptop_path = _checked(project, spec['laptop_context'])
    speedup = spec['assumed_speedup']
    _require(type(speedup) in (int, float) and isfinite(speedup) and speedup > 0,
             'Expected a positive finite timing speedup assumption')
    old, cloud, laptop = original['manifest'], read_json(cloud_path), read_json(laptop_path)
    ids = old['expected_case_ids']
    _require((cloud['kind'], cloud['status'], cloud['profile']) == ('benchmark', 'succeeded', 'paper')
             and all(cloud[k] == old[k] for k in ('case_design', 'expected_case_ids', 'profile_hash', *_BINDINGS[2:]))
             and cloud['case_manifests'].keys() == cloud['case_manifest_hashes'].keys() == set(ids),
             'Timing rerun must cover the same complete paper design and calibration')
    _require(laptop['kind'] == 'benchmark_cases' and laptop['profile'] == 'paper'
             and laptop['case_order'] == ids and laptop['case_design'] == cloud['case_design']
             and all(laptop['run'][k] == cloud[k] for k in _BINDINGS),
             'Laptop checkpoints do not match the timing rerun')

    def measure(path, cid, source):
        run = read_json(path)
        policy = run['policies'][_NEW]
        entry = run['artifacts']['timing:' + _NEW]
        _require(run['status'] == policy['status'] == 'succeeded' and run['case_id'] == cid
                 and all(run[k] == source[k] for k in _BINDINGS)
                 and entry['path'] == policy['timing'], f'Unbound timing records: {cid}')
        times = _observations(_checked(path.parent, entry))
        _require(times, f'Missing timing records: {cid}')
        config = [run['artifacts'].get(k) for k in ('config', 'policy_configs')]
        return times, config

    cloud_root, notebook_root = cloud_path.parent, laptop_path.parent
    full, local, subsets, scenarios = [], [], ([], []), defaultdict(int)
    checkpoint_hash = fingerprint(laptop)
    for cid in ids:
        cloud_case = _checked(cloud_root, {'path': cloud['case_manifests'][cid], 'sha256': cloud['case_manifest_hashes'][cid]})
        times, config = measure(cloud_case, cid, cloud)
        full.extend(times)
        relative = f'cases/{cid}'
        if not (notebook_root / relative / 'receipt.json').is_file():
            continue
        receipt = read_json(member(notebook_root, relative + '/receipt.json'))
        local_case = _checked(notebook_root, {'path': relative + '/run/manifest.json', 'sha256': receipt['manifest_sha256']})
        _require(receipt['case_id'] == cid and receipt['binding_sha256'] == fingerprint([checkpoint_hash, cid, receipt['manifest_sha256']]),
                 f'Laptop timing checkpoint receipt mismatch: {cid}')
        laptop_times, laptop_config = measure(local_case, cid, cloud)
        old_case = _checked(benchmarks / 'paper', {'path': old['case_manifests'][cid], 'sha256': old['case_manifest_hashes'][cid]})
        old_times, old_config = measure(old_case, cid, old)
        _require(config == laptop_config == old_config, f'Unmatched timing case configuration: {cid}')
        local.extend(laptop_times)
        subsets[0].extend(old_times)
        subsets[1].extend(times)
        scenarios[cloud['case_design'][cid]['scenario_id']] += 1
    _require(local, 'No complete laptop checkpoint to compare')
    p95 = lambda times: quantiles(times, n=20, method='inclusive')[-1]
    summary_entry = cloud['summary_artifacts']['summary']
    _require(summary_entry == cloud['artifacts']['summary'], 'Unbound timing rerun summary')
    gates = read_json(_checked(cloud_root, summary_entry))['gates']
    gate = gates['criteria']['planning_p95_s']
    _require(gates['planning_decision_count'] == len(full) and gates['registered_design_matches']
             and gate['operator'] == '<' and gate['threshold'] == 5 and isclose(gate['value'], p95(full), rel_tol=1e-12)
             and gate['status'] == ('passed' if gate['value'] < gate['threshold'] else 'failed'),
             'Timing rerun verdict differs from its recorded raw timings')
    estimated_p95 = gate['value'] / speedup
    return dict(cloud_cases=len(ids), cloud_decisions=len(full), cloud_gate=gate, cloud_manifest=spec['cloud_manifest'],
                laptop_cases=sum(scenarios.values()), laptop_scenarios=dict(scenarios), laptop_p95_s=p95(local),
                laptop_decisions=len(local), laptop_under_5_s=sum(x < 5 for x in local), laptop_context=spec['laptop_context'],
                original_subset_p95_s=p95(subsets[0]), cloud_subset_p95_s=p95(subsets[1]),
                original_subset_decisions=len(subsets[0]), cloud_subset_decisions=len(subsets[1]),
                assumed_speedup=speedup, estimated_p95_s=estimated_p95, estimate_below_threshold=estimated_p95 < gate['threshold'])


def load_evidence(benchmarks: Path, project: Path, ui_dir: Path, *, timing_followup: Path | None = None) -> dict:
    """Return JSON-safe evidence with portable manifest paths; reject smoke/partial substitutes."""
    _require(all(Path(p).is_absolute() for p in (benchmarks, project, ui_dir)), 'Evidence roots must be absolute paths')
    benchmarks, project, ui_dir = (Path(p).resolve(strict=True) for p in (benchmarks, project, ui_dir))
    profiles, research_selection, tle = {}, None, None
    for profile in PROFILES:
        path = member(benchmarks, f'{profile}/manifest.json')
        root, m = path.parent, read_json(path)
        plan = study_design()['benchmarks'][profile]
        _require((m['schema_version'], m['kind'], m['profile'], m['status']) == (2, 'benchmark', profile, 'succeeded')
                 and m['profile_config'] == plan and m['profile_hash'] == fingerprint(plan), f'Wrong or incomplete profile: {profile}')
        _provenance(m, profiles['paper']['manifest'] if profiles else None)
        selected = _calibration(root, m, plan['purpose'])
        if profile == 'paper':
            research_selection = selected
        elif profile != 'tle':
            _require(all(m[k] == profiles['paper']['manifest'][k] for k in _BINDINGS), 'Synthetic studies use different frozen inputs')
        else:
            _require(selected['policies'] == research_selection['policies'] and selected['strongest_baseline'] == research_selection['strongest_baseline']
                     and selected['provenance']['source_selection_hash'] == profiles['paper']['manifest']['selection_hash'],
                     'TLE did not inherit the frozen synthetic selection')
        summary_key = 'scaling' if profile == 'scaling' else 'summary'
        required = {summary_key, 'scaling_samples'} if profile == 'scaling' else {summary_key, 'statistics', 'policy_metrics', 'paired_figure'}
        files = _artifacts(root, m, required)
        _require(required <= m['summary_artifacts'].keys() and all(m['artifacts'].get(k) == e for k, e in m['summary_artifacts'].items()),
                 'Unbound summary artifacts')
        summary = read_json(files[summary_key])
        raw_rows, frozen, planning = _published_runs(root, m, case_specs(profile), selected)
        if profile == 'scaling':
            _check_scaling(m, summary, files, selected)
        else:
            _check_summary(m, summary, raw_rows, planning)
        if frozen is not None:
            tle = dict(dataset_id=frozen['dataset_id'], t0_utc=frozen['t0_utc'], eligible_count=frozen['eligible_count'],
                       selected_count=len(frozen['sat_ids']), raw_sha256=frozen['artifacts']['raw']['sha256'],
                       selected_sha256=frozen['artifacts']['selected']['sha256'], sgp4_error_samples=frozen['propagation']['sgp4_error_samples'])
        profiles[profile] = dict(manifest=m, summary=summary, manifest_sha256=file_hash(path))
    result = dict(schema_version=1, profiles=profiles, selection=research_selection, tle=tle,
                  references=_references(project), ui=_ui(ui_dir, benchmarks))
    if timing_followup is not None:
        result['timing_followup'] = _timing_followup(timing_followup, project, benchmarks, profiles['paper'])
    return result


def main():
    parser = argparse.ArgumentParser(description='Read and verify the registered materials evidence; write JSON to stdout.')
    for arg in ('benchmark', 'project', 'ui'):
        parser.add_argument('--' + arg, type=Path, required=True)
    parser.add_argument('--timing-followup', type=Path)
    args = parser.parse_args()
    try:
        data = load_evidence(args.benchmark, args.project, args.ui, timing_followup=args.timing_followup)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Invalid materials evidence: {exc}\n')
    sys.stdout.buffer.write(canonical(data) + b'\n')


if __name__ == '__main__':
    main()
