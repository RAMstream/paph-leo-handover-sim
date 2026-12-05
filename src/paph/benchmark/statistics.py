"""Paired benchmark reports. The replicate is an exogenous seed, never a UE or a tick."""
from __future__ import annotations

from collections import defaultdict
import csv
import errno
from functools import lru_cache
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from paph.io import canonical, file_hash, fingerprint, member, read_json, write_json

_BOOTSTRAP_SEED = 20261202
_RESAMPLES = 10_000
_NEW = 'risk_aware_mpc'
_PRIMARY = ('p10_satisfaction', 'critical_loss', 'goodput_bps', 'p95_one_way_delay_ms')
_METRICS = (*_PRIMARY, 'critical_pending_ratio', 'critical_unserved_ue_time_ratio', 'critical_shortage_ue_s',
            'worst_satisfaction', 'jain', 'service_debt_bits', 'satellite_switch_count', 'gateway_switch_count',
            'reconnection_count', 'confirmation_failure_count', 'physical_path_loss_count', 'capacity_rejection_count',
            'constraint_violation_count')
_DESCRIPTIVE = ('duration_s', 'generated_bits', 'delivered_bits', 'dropped_bits', 'pending_bits',
                'critical_unserved_ue_s', 'critical_demand_ue_s', 'predicted_joint_capacity_violation_rate',
                'observed_load_upper_coverage', 'observed_rate_lower_coverage', 'decision_count',
                'planning_p95_s', 'solver_fallback_count', 'solver_limit_count')
_FILES = {'summary': 'summary.json', 'statistics': 'statistics.csv', 'policy_metrics': 'policy_metrics.csv',
          'paired_figure': 'paired_differences.png'}
_INPUT_ERRORS = (ValueError, FileNotFoundError, KeyError, TypeError, OverflowError, csv.Error)


@lru_cache(maxsize=16)
def _indices(n: int) -> np.ndarray:
    # Identical seed ordering and index stream across metrics and scenarios.
    result = np.random.default_rng(_BOOTSTRAP_SEED).integers(n, size=(_RESAMPLES, n))
    result.flags.writeable = False
    return result


def paired_bootstrap(new, baseline) -> dict:
    """Percentile CI of paired mean differences and of (mean new − mean base) / mean base.

    Caller aligns complete pairs and sorts by seed before calling. A zero baseline in
    any bootstrap replicate makes the relative interval undefined, not a discarded draw.
    """
    x, b = np.asarray(new, dtype=float), np.asarray(baseline, dtype=float)
    if x.ndim != 1 or x.shape != b.shape or not np.isfinite(x).all() or not np.isfinite(b).all():
        raise ValueError('Paired bootstrap requires two aligned finite vectors')
    result = dict(n=len(x), new_mean=None, baseline_mean=None, absolute_diff=None, absolute_ci=None,
                  relative_diff=None, relative_ci=None)
    if not len(x):
        return result
    d = x - b
    indices = _indices(len(d))
    delta = d[indices].mean(axis=1)
    base = b[indices].mean(axis=1)
    point, denominator = float(d.mean()), float(b.mean())
    result.update(new_mean=float(x.mean()), baseline_mean=denominator, absolute_diff=point,
                  absolute_ci=np.quantile(delta, [0.025, 0.975], method='linear').tolist())
    if denominator != 0:
        result['relative_diff'] = point / denominator
        if np.all(base != 0):
            result['relative_ci'] = np.quantile(delta / base, [0.025, 0.975], method='linear').tolist()
    return result


def _input(root: Path, run: dict, key: str, rel: str) -> Path:
    entry = run['artifacts'][key]
    path = member(root, rel)
    if entry['path'] != rel or file_hash(path) != entry['sha256']:
        raise ValueError('Artifact does not match its recorded hash')
    return path


def _observations(path: Path) -> list[float]:
    result = []
    with path.open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        if not {'prediction_ms', 'selection_ms'} <= set(reader.fieldnames or ()):
            raise ValueError('Missing prediction/selection timing columns')
        for row in reader:
            prediction, selection = float(row['prediction_ms']), float(row['selection_ms'])
            t = (prediction + selection) / 1000
            if not math.isfinite(t) or min(prediction, selection) < 0:
                raise ValueError('Invalid planning duration')
            result.append(t)
    return result


def _case_rows(root: Path, manifest: dict) -> tuple[list[dict], dict, list[float], bool]:
    rows, planning, case_errors = [], [], {}
    research_budget = True
    design = manifest.get('case_design', {})
    expected, refs = manifest['expected_case_ids'], manifest['case_manifests']
    if not expected or len(expected) != len(set(expected)) or not refs.keys() <= set(expected):
        raise ValueError('Invalid benchmark case registry')
    if design and set(design) != set(expected):
        raise ValueError('Case design does not enumerate the expected cases')
    for case in sorted(expected):
        spec = design.get(case, {})
        run = None
        try:
            rel = refs[case]
            if rel != f'cases/{case}/manifest.json':
                raise ValueError('Invalid case manifest reference')
            child = member(root, rel)
            if 'case_manifest_hashes' in manifest and manifest['case_manifest_hashes'][case] != file_hash(child):
                raise ValueError('Case manifest hash mismatch')
            record = read_json(child)
            if (record['kind'] != 'run' or record['schema_version'] != 2 or record['case_id'] != case
                    or record['status'] not in ('succeeded', 'incomplete')
                    or any(record[k] != manifest[k] for k in ('calibration_hash', 'selection_hash'))
                    or any(record[k] != spec[k] for k in ('scenario_id', 'seed', 'terminal_count') if k in spec)
                    or ('policy_ids' in spec and set(record['policy_ids']) != set(spec['policy_ids']))):
                raise ValueError('Run does not match the registered case design')
            if len(set(record['policy_ids'])) != len(record['policy_ids']):
                raise ValueError('Duplicate policy ID')
            if not spec:
                spec = record
            if manifest['profile'] == 'paper' and _NEW in record['policy_ids']:
                config = read_json(_input(child.parent, record, 'config', record['config']))
                if 'policy_configs' in record:
                    overrides = read_json(_input(child.parent, record, 'policy_configs', record['policy_configs']))
                    config = overrides.get(_NEW, config)
                research_budget &= config['planning']['budget_mode'] == 'research'
            if record['status'] != 'succeeded':
                case_errors[case] = 'incomplete_run'
            run = record
        except _INPUT_ERRORS as exc:
            case_errors[case] = f'unavailable_case:{type(exc).__name__}'
        base = dict(case_id=case, scenario_id=spec.get('scenario_id'), seed=spec.get('seed'),
                    variant=spec.get('variant', 'main'), terminal_count=spec.get('terminal_count'))
        for p in sorted(spec.get('policy_ids', ())):
            row = dict(**base, policy_id=p, status='failed', error=None, timing_status='not_run', timing_error=None)
            rows.append(row)
            if run is None:
                row['error'] = case_errors[case]
                continue
            outcome = run['policies'].get(p, {})
            if outcome.get('status') != 'succeeded':
                row['error'] = outcome.get('error', 'missing_policy_result')
                continue
            try:
                data = read_json(_input(child.parent, run, 'summary:' + p, outcome['summary']))
                if not all(k in data for k in _PRIMARY):
                    raise ValueError('Missing primary metric')
                measured = {k: data.get(k) for k in (*_METRICS, *_DESCRIPTIVE)}
                if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v))
                       for v in measured.values()):
                    raise ValueError('Invalid scalar metric')
                row.update(**measured, no_service=data.get('no_service'),
                           solver_stage_status_counts=data.get('solver_stage_status_counts'),
                           critical_outage_by_cause_ue_s=data.get('critical_outage_by_cause_ue_s'),
                           summary=f"cases/{case}/{outcome['summary']}", status='succeeded')
            except _INPUT_ERRORS as exc:
                row['error'] = f'invalid_summary:{type(exc).__name__}'
            try:
                samples = _observations(_input(child.parent, run, 'timing:' + p, outcome['timing']))
                if row.get('decision_count') is not None and len(samples) != row['decision_count']:
                    raise ValueError('Decision count does not match timing rows')
                row['timing_status'] = 'succeeded'
                if p == _NEW:
                    planning.extend(samples)
            except _INPUT_ERRORS as exc:
                row.update(timing_status='failed', timing_error=f'invalid_timing:{type(exc).__name__}')
    return rows, case_errors, planning, research_budget


def _comparisons(groups: dict, profile: str, strongest: str | None):
    variants = sorted({v for v, _ in groups})
    if profile == 'ablation':
        for v in variants:
            if v not in ('reference', 'execution_bbm', 'execution_mbb'):
                yield (v, _NEW), ('reference', _NEW)
        for p in sorted({p for v, p in groups if v in ('execution_bbm', 'execution_mbb')}):
            yield ('execution_mbb', p), ('execution_bbm', p)
    else:
        for v in variants:
            baselines = {p for variant, p in groups if variant == v and p != _NEW}
            if strongest is not None and profile == 'paper':
                baselines.add(strongest)
            for p in sorted(baselines):
                yield (v, _NEW), (v, p)


def _paired_rows(rows: list[dict], profile: str, strongest: str | None) -> list[dict]:
    groups = defaultdict(dict)
    for row in rows:
        group = groups[row['variant'], row['policy_id']]
        instance = (row['scenario_id'], row['seed'])
        if instance in group:
            raise ValueError('Repeated (variant, policy, scenario, seed) is not an independent replicate')
        group[instance] = row
    stats = []
    for new, base in _comparisons(groups, profile, strongest):
        a, b = groups[new], groups[base]
        keys = a.keys() | b.keys()
        scenarios = sorted({s for s, _ in keys})
        for scope, requested in [('scenario', [s]) for s in scenarios] + [('overall', scenarios)]:
            seeds = sorted({i for s, i in keys if s in requested})
            pairs = [[(a.get((s, i)), b.get((s, i))) for s in requested] for i in seeds]
            failures = [sum(any(row is None or row['status'] != 'succeeded' for row in pair) for pair in block)
                        for block in pairs]
            for metric in _METRICS:
                x, y, matched = [], [], []
                for seed, block, failed in zip(seeds, pairs, failures, strict=True):
                    if failed or any(row.get(metric) is None for pair in block for row in pair):
                        continue
                    # Average each arm within seed BEFORE resampling. Never fill an absent
                    # scenario with its mean or use a different scenario weight for one seed.
                    x.append(math.fsum(ra[metric] for ra, _ in block) / len(block))
                    y.append(math.fsum(rb[metric] for _, rb in block) / len(block))
                    matched.append(seed)
                failed = sum(count != 0 for count in failures)
                stats.append(dict(scope=scope, scenario_id=requested[0] if scope == 'scenario' else None,
                                  variant=new[0], policy_id=new[1], baseline_variant=base[0], baseline_id=base[1],
                                  metric=metric, expected_n=len(seeds), matched_seeds=matched,
                                  failed_pairs=failed, failed_case_pairs=sum(failures),
                                  undefined_pairs=len(seeds) - failed - len(matched), **paired_bootstrap(x, y)))
    return stats


def _gates(profile, status, strongest, stats, planning, research_budget):
    # Prospective test: only the validation-selected baseline on the complete paper profile.
    primary = [r for r in stats if r['scope'] == 'overall' and r['policy_id'] == _NEW and
               r['baseline_id'] == strongest and r['n'] == r['expected_n']]
    def bound(metric, interval, end):
        hits = [r[interval] for r in primary if r['metric'] == metric]
        return hits[0][end] if len(hits) == 1 and hits[0] is not None else None

    p95 = float(np.quantile(planning, 0.95, method='linear')) if planning else None
    continuity = bound('critical_loss', 'absolute_ci', 1)
    checks = [('p10_satisfaction', 'absolute_ci_lower', '>', 0, bound('p10_satisfaction', 'absolute_ci', 0)),
              ('critical_loss', 'absolute_ci_upper', '<=', 0.001, continuity),
              ('goodput_bps', 'relative_ci_lower', '>=', -0.02, bound('goodput_bps', 'relative_ci', 0)),
              ('p95_one_way_delay_ms', 'relative_ci_upper', '<=', 0.10, bound('p95_one_way_delay_ms', 'relative_ci', 1)),
              ('planning_p95_s', 'pooled_decision_p95', '<', 5, p95 if research_budget else None)]
    applicable = profile == 'paper'
    eligible = applicable and status == 'succeeded' and strongest is not None and research_budget
    criteria = {}
    for key, statistic, op, limit, value in checks:
        outcome = 'not_applicable' if not applicable else 'indeterminate'
        if eligible and value is not None:
            passed = {'>': value > limit, '>=': value >= limit, '<=': value <= limit, '<': value < limit}[op]
            outcome = 'passed' if passed else 'failed'
        criteria[key] = dict(statistic=statistic, operator=op, threshold=limit, value=value, status=outcome)
    outcomes = {c['status'] for c in criteria.values()}
    overall = next(s for s in ('not_applicable', 'indeterminate', 'failed', 'passed') if s in outcomes)
    return dict(status=overall, criteria=criteria, planning_p95_s=p95, planning_decision_count=len(planning),
                critical_continuity_improved=continuity < 0 if eligible and continuity is not None else None)


def _write_csv(path: Path, rows: list[dict], leading: tuple[str, ...]) -> None:
    # Put identity/status first and serialize nested values as JSON, not Python repr.
    fields = [*leading, *sorted({k for row in rows for k in row}.difference(leading))]
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: canonical(v).decode() if isinstance(v, (dict, list)) else v for k, v in row.items()})


def _publish(root: Path, manifest: dict, summary: dict) -> None:
    from paph.benchmark.plots import plot_paired

    # Each manifest pins a complete immutable report generation. A crash during
    # regeneration cannot leave half the CSV/figure set behind a published manifest.
    with TemporaryDirectory(prefix='.summarize-', dir=root) as tmp:
        tmp = Path(tmp)
        stage = tmp / 'files'
        stage.mkdir()
        write_json(stage / _FILES['summary'], summary)
        _write_csv(stage / _FILES['statistics'], summary['statistics'],
                   ('scope', 'scenario_id', 'variant', 'policy_id', 'baseline_variant', 'baseline_id', 'metric', 'n'))
        _write_csv(stage / _FILES['policy_metrics'], summary['rows'],
                   ('case_id', 'scenario_id', 'variant', 'seed', 'terminal_count', 'policy_id', 'status', 'timing_status'))
        plot_paired(summary, stage / _FILES['paired_figure'])
        digests = {k: file_hash(stage / name) for k, name in _FILES.items()}
        prefix = 'summaries/' + fingerprint(digests)
        generation = root / prefix
        if generation.parent.is_symlink():
            raise ValueError('Invalid summary directory')
        generation.parent.mkdir(exist_ok=True)
        try:
            stage.rename(generation)
        except OSError as exc:
            if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            if any(file_hash(member(root, f'{prefix}/{name}')) != digests[k] for k, name in _FILES.items()):
                raise ValueError('Damaged report generation') from exc
        entries = {k: dict(path=f'{prefix}/{name}', sha256=digests[k]) for k, name in _FILES.items()}
        artifacts = {k: v for k, v in manifest.get('artifacts', {}).items() if k not in manifest.get('summary_artifacts', {})}
        manifest.update(status=summary['status'], summary_artifacts=entries, artifacts={**artifacts, **entries})
        write_json(tmp / 'manifest.json', manifest)
        (tmp / 'manifest.json').replace(root / 'manifest.json')
        # Convenience names only; manifest consumers never depend on this pointer.
        for name in _FILES.values():
            link = tmp / name
            link.symlink_to(f'{prefix}/{name}')
            link.replace(root / name)


def summarize_benchmark(root: Path) -> dict:
    """Read the registered cases only; preserve partial/undefined results without asserting a claim."""
    root = Path(root).resolve(strict=True)
    manifest = read_json(member(root, 'manifest.json'))
    if (manifest['schema_version'], manifest['kind']) != (2, 'benchmark'):
        raise ValueError('Expected a schema v2 benchmark manifest')
    profile = manifest['profile']
    if profile == 'scaling':
        entry = next(e for e in manifest['summary_artifacts'].values() if e['path'] == 'scaling.json')
        path = member(root, entry['path'])
        if file_hash(path) != entry['sha256']:
            raise ValueError('Scaling report hash mismatch')
        return read_json(path)
    strongest = None
    if manifest['selection_hash'] is not None:
        path = member(root, 'calibration/selection.json')
        if file_hash(path) != manifest['selection_hash']:
            raise ValueError('Selection hash mismatch')
        strongest = read_json(path)['strongest_baseline']
        if strongest == _NEW or ('strongest_baseline' in manifest and strongest != manifest['strongest_baseline']):
            raise ValueError('Invalid validation baseline binding')
    rows, cases, planning, research = _case_rows(root, manifest)
    stats = _paired_rows(rows, profile, strongest)
    by_case = {k: {'policies': 0, 'timings': 0, 'timings_not_run': 0} for k in manifest['expected_case_ids']}
    for row in rows:
        record = by_case[row['case_id']]
        record['policies'] += row['status'] == 'failed'
        record['timings'] += row['timing_status'] == 'failed'
        record['timings_not_run'] += row['timing_status'] == 'not_run'
    failed_cases = {k: v for k, v in by_case.items() if k in cases or any(v.values())}
    failures = dict(cases=len(failed_cases), case_errors=cases, by_case=failed_cases,
                    **{key: sum(c[key] for c in failed_cases.values()) for key in ('policies', 'timings', 'timings_not_run')})
    registered = None
    if profile == 'paper':
        from paph.benchmark.runner import case_specs
        # A trimmed registry with all *listed* pairs intact is not the registered paper study.
        registered = manifest.get('case_design') == {s.case_id: s.design() for s in case_specs('paper')}
    status = 'incomplete' if (failed_cases or registered is False or any(r['failed_pairs'] for r in stats)) else 'succeeded'
    gates = _gates(profile, status, strongest, stats, planning, research)
    gates['registered_design_matches'] = registered
    summary = dict(schema_version=2, benchmark_id=manifest['benchmark_id'], profile=profile, status=status,
                   strongest_baseline=strongest, failures=failures, rows=rows, statistics=stats, gates=gates,
                   bootstrap=dict(seed=_BOOTSTRAP_SEED, resamples=_RESAMPLES, confidence=0.95,
                                  unit='paired exogenous seed, equal scenario weights within seed',
                                  relative_estimand='difference of means / mean baseline'),
                   interpretation={'scenario': 'Exploratory; not a substitute for the overall registered gates.',
                                   'risk': 'Predicted joint capacity violation is a model estimate. Forecast coverage, '
                                   'physical path losses, confirmation failures and realized constraint violations are '
                                   'separate observations, not an observed probability for an unexecuted plan.',
                                   'delay': 'Delivery-bit-weighted one-way latency; interpret with critical loss and satisfaction.',
                                   'timing': 'Research gate pools prediction + selection wall seconds across risk-aware decisions only.'})
    _publish(root, manifest, summary)
    return summary
