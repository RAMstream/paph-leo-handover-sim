"""Freeze priors, evaluate disjoint validation windows, then fit held-out innovations."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from importlib.resources import files
from itertools import product
from math import fsum
from multiprocessing import get_context
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import yaml

from paph.benchmark.checkpoints import ValidationReceipts
from paph.config import ExperimentConfig, scenario_config
from paph.environment.scenario import ScenarioWorld, build_world
from paph.io import file_hash, fingerprint, member, publication, read_json, write_json
from paph.planning.calibration import (CalibrationKey, CalibrationTrace, fit_calibration, fit_priors,
                                      load_calibration, save_calibration)
from paph.policies.base import POLICY_IDS, build_selector
from paph.simulation.engine import run_simulation


@lru_cache(maxsize=1)
def study_design() -> dict:
    source = files('paph').joinpath('resources', 'configs', 'benchmarks', 'study.yaml')
    return yaml.safe_load(source.read_bytes())


def ordered_map(fn, tasks):
    """Separate process per simultaneous experiment, deterministic output order."""
    tasks = tuple(tasks)
    jobs = int(os.environ.get('PAPH_JOBS', '1'))
    if jobs < 1:
        raise ValueError('PAPH_JOBS must be a positive integer')
    if jobs == 1 or len(tasks) < 2:
        yield from map(fn, tasks)
    else:
        with ProcessPoolExecutor(max_workers=min(jobs, len(tasks)), mp_context=get_context('spawn')) as pool:
            yield from pool.map(fn, tasks)


def paired_phases(schedule):
    seeds = schedule['seeds']
    phases = schedule['phases_s'] if 'phases_s' in schedule else [schedule['phase_s']] * len(seeds)
    return tuple(zip(seeds, phases, strict=True))


def shuffled(items, *identity):
    # Use a stream independent from both environmental generation and planner sampling.
    rng = np.random.default_rng(int(fingerprint([study_design()['settings']['order_seed'], *identity]), 16))
    return tuple(items[int(i)] for i in rng.permutation(len(items)))


def dataset_input(profile: str, dataset_path: Path | None) -> tuple[Path | None, dict]:
    if profile != 'tle':
        if dataset_path is not None:
            raise ValueError('Only the tle profile accepts a frozen dataset')
        return None, {}
    if dataset_path is None:
        raise ValueError('tle requires an explicit frozen dataset manifest')
    path = Path(dataset_path).resolve(strict=True)
    if path.is_dir():
        path = member(path, 'manifest.json')
    doc = read_json(path)
    dataset = doc.get('dataset_id')
    if not isinstance(dataset, str) or not dataset or dataset in {'synthetic', 'fixture'} or not doc.get('artifacts'):
        raise ValueError('Expected a frozen TLE dataset with a stable ID and artifact hashes')
    for entry in doc['artifacts'].values():
        if file_hash(member(path.parent, entry['path'])) != entry['sha256']:
            raise ValueError('Frozen TLE artifact hash mismatch')
    return path, {'dataset_id': dataset, 'dataset_manifest_hash': file_hash(path)}


def _params(cfg: ExperimentConfig, params: dict) -> ExperimentConfig:
    if not params:
        return cfg
    values = cfg.model_dump()
    for key, value in params.items():
        if key == 'risk_quantile':
            values['planning'][key] = value
        else:
            values[key] = value
    return ExperimentConfig.model_validate(values)


def apply_selection(cfg: ExperimentConfig, policy_id: str, selection_doc: dict) -> ExperimentConfig:
    params = selection_doc['policies'][policy_id]
    if set(params) != set(study_design()['settings']['effective_parameters'][policy_id]):
        raise ValueError(f'Invalid effective planner parameters: {policy_id}')
    return _params(cfg, params)


def checked_bundle(root: Path, *, purpose: str, dataset_id: str, dataset_hash: str | None = None):
    meta = read_json(member(root, 'manifest.json'))
    if (meta.get('schema_version') != 2 or meta.get('kind') != 'calibration' or
            meta.get('status') != 'succeeded' or meta.get('purpose') != purpose or meta.get('dataset_id') != dataset_id):
        raise ValueError(f'Expected {purpose} calibration for dataset {dataset_id}')
    if purpose == 'tle' and (not dataset_hash or meta.get('dataset_manifest_hash') != dataset_hash):
        raise ValueError('TLE calibration belongs to a different frozen input')
    artifacts = meta['artifacts']
    for key, name in [('selection', 'selection.json'), ('predictor', 'predictor.json'), ('blocks', 'blocks.npz')]:
        if artifacts.get(key, {}).get('path') != name:
            raise ValueError(f'Missing calibration artifact: {key}')
    for entry in artifacts.values():
        if file_hash(member(root, entry['path'])) != entry['sha256']:
            raise ValueError(f'Calibration artifact hash mismatch: {entry["path"]}')
    if (meta.get('selection_hash') != artifacts['selection']['sha256'] or
            meta.get('calibration_hash') != artifacts['predictor']['sha256']):
        raise ValueError('Calibration manifest hash binding mismatch')
    predictor = read_json(root / 'predictor.json')['predictor']
    if predictor['key']['dataset_id'] != dataset_id or predictor['blocks_sha256'] != artifacts['blocks']['sha256']:
        raise ValueError('Calibration predictor does not bind the given dataset and innovations')
    selected = read_json(root / 'selection.json')
    effective = study_design()['settings']['effective_parameters']
    if (selected.get('purpose') != purpose or selected.get('schema_version') != 2 or
            set(selected.get('policies', {})) != set(POLICY_IDS) or
            any(set(selected['policies'][p]) != set(effective[p]) for p in POLICY_IDS)):
        raise ValueError('Frozen selection does not specify each policy’s effective parameters')
    if purpose in {'research', 'tle'} and selected.get('strongest_baseline') not in set(POLICY_IDS) - {'risk_aware_mpc'}:
        raise ValueError('Research calibration lacks a validation-selected baseline')
    return meta, selected


def _configurations(plan, schedule, dataset_path, dataset, **overrides):
    for scenario in plan['scenarios']:
        for seed, phase in paired_phases(schedule):
            data = {'duration_s': plan['duration_s'], 'phase_s': phase, 'seed': seed, **overrides}
            if dataset_path is not None:
                data.update(orbit_dataset_id=dataset['dataset_id'], constellation={'dataset_path': dataset_path})
            yield scenario_config(scenario, terminal_count=plan['terminal_count'], overrides=data)


def _observed(world, start, stop):
    return CalibrationTrace(world.geometry.full_sat_ids, world.geometry.site_ids,
                            world.background_load[start:stop], world.site_attenuation_db[start:stop])


def _observations(configs, start_s, stop_s, cache, records):
    traces = []
    geometry = None
    first_cfg = None
    key = None
    for cfg in configs:
        world = build_world(cfg, cache_dir=cache)
        current = CalibrationKey.from_geometry(world.geometry, cfg)
        if key is None:
            key, first_cfg, geometry = current, cfg, world.geometry
        else:
            current.require_match(key)
        trace = _observed(world, round(start_s / cfg.dt_sim), round(stop_s / cfg.dt_sim))
        traces.append(trace)
        normalized = cfg.model_dump(mode='json')
        normalized['constellation']['dataset_path'] = None  # frozen dataset is bound separately by SHA-256
        records.append({'scenario_id': cfg.scenario_id, 'seed': cfg.seed, 'phase_s': cfg.phase_s,
                        'config_hash': fingerprint(normalized), 'observed_s': [start_s, stop_s],
                        'ticks': len(trace.load), 'load_sha256': sha256(trace.load).hexdigest(),
                        'attenuation_sha256': sha256(trace.attenuation_db).hexdigest()})
        del world
    return geometry, first_cfg, traces


def _scoring_config(cfg: ExperimentConfig, start_s: float) -> ExperimentConfig:
    tick = round(start_s / cfg.dt_sim)
    if tick * cfg.dt_sim != start_s or not 0 < start_s < cfg.duration_s:
        raise ValueError('Validation split must be an interior microstep boundary')
    return cfg.model_copy(update={'duration_s': cfg.duration_s - start_s, 'phase_s': cfg.phase_s + start_s})


def _suffix(world: ScenarioWorld, tick: int, start_s: float) -> ScenarioWorld:
    geo = world.geometry
    geo_fields = ('elevation_deg', 'rem_vis_s', 'clear_snr_db', 'range_km', 'user_delay_ms', 'feeder_delay_ms')
    geo = replace(geo, times_s=geo.times_s[tick:] - start_s, **{k: getattr(geo, k)[tick:] for k in geo_fields})
    fields = ('background_load', 'site_attenuation_db', 'satellite_fault', 'gateway_fault',
              'gateway_capacity_bps', 'arrival_rates_bps')
    return replace(world, geometry=geo, **{k: getattr(world, k)[tick:] for k in fields})


def scoring_window(world: ScenarioWorld, cfg: ExperimentConfig, start_s: float):
    """Rebase executor time only. Slice original geometry, injected shocks and arrivals, including forecast tail."""
    scoring = _scoring_config(cfg, start_s)
    return _suffix(world, round(start_s / cfg.dt_sim), start_s), scoring


def parameter_trials(grid):
    effective = study_design()['settings']['effective_parameters']
    return tuple((p, dict(zip(keys, values))) for p in POLICY_IDS for keys in (effective[p],)
                 for values in product(*(grid[k] for k in keys)))


def _validate(cfg, *, cache, provisional, score_from, trials, receipts: ValidationReceipts | None = None):
    scoring = _scoring_config(cfg, score_from)
    base_hash = fingerprint(cfg.model_dump(mode='json')) if receipts is not None else None
    world = None
    rows = []
    for policy, params in shuffled(trials, 'validation', cfg.scenario_id, cfg.seed):
        effective = _params(scoring, params)
        header = {'scenario_id': cfg.scenario_id, 'seed': cfg.seed, 'phase_s': cfg.phase_s, 'policy_id': policy,
                  'parameters': params, 'scored_s': [score_from, cfg.duration_s]}
        if receipts is not None:
            identity = {'context_hash': receipts.context_hash, 'base_config_hash': base_hash, 'trial': header,
                        'effective_config_hash': fingerprint(effective.model_dump(mode='json'))}
            row = receipts.load(identity)
            if row is not None:
                rows.append(row)
                continue
        if world is None:
            source = build_world(cfg, cache_dir=cache)
            library = load_calibration(provisional, source.geometry, cfg,
                                       expected_hash=receipts.predictor_hash if receipts is not None else None)
            world = replace(_suffix(source, round(score_from / cfg.dt_sim), score_from), calibration=library)
            del source
        summary = run_simulation(build_selector(policy, effective.selector_config()), world, effective).summary
        if summary['critical_loss'] is None or summary['p10_satisfaction'] is None:
            raise ValueError('Cannot select parameters on an undefined validation metric')
        row = {**header, 'summary': summary}
        rows.append(receipts.commit(identity, row) if receipts is not None else row)
    return rows


def _choose(rows, configs, trials):
    """Equal-weight per-scenario means; ties use the preregistered parameter/policy order."""
    observed = defaultdict(dict)
    expected = {(cfg.scenario_id, cfg.seed) for cfg in configs}
    for row in rows:
        key = row['policy_id'], tuple(sorted(row['parameters'].items()))
        case = row['scenario_id'], row['seed']
        if case in observed[key]:
            raise ValueError('Duplicate validation observation')
        observed[key][case] = row['summary']
    scenarios = sorted({s for s, _ in expected})
    best, scores = {}, []
    for policy, params in trials:
        group = observed[policy, tuple(sorted(params.items()))]
        if set(group) != expected:
            raise ValueError('Incomplete validation matrix; cannot freeze a selection')
        def mean(metric):
            means = []
            for scenario in scenarios:
                values = [group[k][metric] for k in sorted(expected) if k[0] == scenario]
                means.append(fsum(values) / len(values))
            return fsum(means) / len(means)
        loss, p10 = mean('critical_loss'), mean('p10_satisfaction')
        score = loss, -p10
        scores.append({'policy_id': policy, 'parameters': params, 'critical_loss': loss, 'p10_satisfaction': p10})
        if policy not in best or score < best[policy][0]:
            best[policy] = score, params
    baseline = min((p for p in POLICY_IDS if p != 'risk_aware_mpc'), key=lambda p: best[p][0])
    return {p: v[1] for p, v in best.items()}, baseline, scores


def calibrate(profile: str, output: Path, *, dataset_path: Path | None = None,
              selection: Path | None = None, checkpoint_dir: Path | None = None) -> dict:
    from paph.simulation.artifacts import provenance
    plans = study_design()['calibration']
    if profile not in plans:
        raise ValueError(f'Unknown calibration profile: {profile}')
    if checkpoint_dir is not None:
        if profile != 'research':
            raise ValueError('Only research calibration accepts --checkpoint-dir')
        checkpoint_dir = Path(checkpoint_dir).resolve()
        destination = Path(output).resolve()
        if checkpoint_dir.is_relative_to(destination) or destination.is_relative_to(checkpoint_dir):
            raise ValueError('Checkpoint and published output directories must be disjoint')
    path, dataset = dataset_input(profile, dataset_path)
    if (selection is not None) != (profile == 'tle'):
        raise ValueError('Only tle calibration requires a frozen synthetic research selection')
    plan = plans[profile]
    dataset_id = dataset.get('dataset_id', plan.get('dataset_id'))
    configure = partial(_configurations, plan, dataset_path=path, dataset=dataset)
    hashes = provenance()
    with publication(Path(output)) as stage, TemporaryDirectory(dir=stage) as work:
        cache = Path(work) / 'geometry'
        selected = {'schema_version': 2, 'purpose': profile, 'strongest_baseline': None,
                    'provenance': {'profile_hash': fingerprint(plan), 'code_hash': hashes['code_hash']}}
        records = {'prior': [], 'library': []}
        paths = {'selection': 'selection.json', 'predictor': 'predictor.json', 'blocks': 'blocks.npz',
                 'observations': 'observations.json'}
        duration = plan['duration_s']
        if profile == 'research':
            split = plan['score_from_s']
            configs = tuple(configure(plan['validation'], horizon_steps=max(plan['grid']['horizon_steps'])))
            geo, cfg, traces = _observations(configs, 0, split, cache, records['prior'])
            library = fit_calibration(geo, cfg, traces)
            priors = library.priors
            del traces
            provisional = stage / 'validation'
            provisional_hashes = save_calibration(library, provisional)
            del library
            paths.update(validation_predictor='validation/predictor.json', validation_blocks='validation/blocks.npz',
                         validation_scores='validation/scores.json', validation_metrics='validation/metrics.json')
            trials = parameter_trials(plan['grid'])
            receipts = None
            if checkpoint_dir is not None:
                receipts = ValidationReceipts.open(checkpoint_dir, {
                    'kind': 'research_validation', 'schema_version': 1, 'provenance': hashes,
                    'plan': plan, 'settings': study_design()['settings'], 'provisional': provisional_hashes,
                    'prior_observations_hash': fingerprint(records['prior']),
                })
            worker = partial(_validate, cache=cache, provisional=provisional, score_from=split, trials=trials,
                             receipts=receipts)
            rows = [r for batch in ordered_map(worker, configs) for r in batch]
            policies, baseline, scores = _choose(rows, configs, trials)
            write_json(provisional / 'metrics.json', rows)
            write_json(provisional / 'scores.json', scores)
            selected.update(policies=policies, strongest_baseline=baseline)
            selected['provenance'].update(validation_metrics_hash=file_hash(provisional / 'metrics.json'),
                                          scoring='Fresh executor, queues and predictor at split; original suffix '
                                                  'and orbit tail, rebased clock. Equal means per scenario; '
                                                  'min critical_loss, max p10_satisfaction, grid then catalog order.')
            lib_configs, lib_start, lib_stop = configure(plan['library']), 0, duration
        elif profile == 'demo':
            effective = study_design()['settings']['effective_parameters']
            selected['policies'] = {p: {k: plan['parameters'][k] for k in effective[p]} for p in POLICY_IDS}
            selected['provenance']['selection_rule'] = 'Fixed demo parameters; no baseline selected.'
            overrides = {k: plan['parameters'][k] for k in ('horizon_steps', 'candidate_limit')}
            geo, cfg, traces = _observations(configure(plan['prior'], **overrides), 0, duration, cache, records['prior'])
            priors = fit_priors(geo, cfg, traces)
            del traces
            lib_configs, lib_start, lib_stop = configure(plan['library'], **overrides), 0, duration
        else:
            source = Path(selection).resolve(strict=True)
            if source.name != 'selection.json':
                raise ValueError('Expected the selection.json from a research calibration package')
            research, original = checked_bundle(source.parent, purpose='research', dataset_id='synthetic')
            selected.update(policies=original['policies'], strongest_baseline=original['strongest_baseline'])
            selected['provenance']['source_selection_hash'] = research['selection_hash']
            # One continuous realization per seed, avoiding resetting the environmental RNG at -600 s.
            prior_schedule = paired_phases(plan['prior'])
            if tuple((seed, t + duration) for seed, t in prior_schedule) != paired_phases(plan['library']):
                raise ValueError('TLE prior and innovations must occupy adjacent intervals of the same seed')
            configs = tuple(configure(plan['prior'], duration_s=2 * duration))
            geo, cfg, traces = _observations(configs, 0, duration, cache, records['prior'])
            priors = fit_priors(geo, cfg, traces)
            del traces
            lib_configs, lib_start, lib_stop = configs, duration, 2 * duration
        write_json(stage / 'selection.json', selected)
        geo, cfg, traces = _observations(lib_configs, lib_start, lib_stop, cache, records['library'])
        final = fit_calibration(geo, cfg, traces, priors=priors)
        save_calibration(final, stage)
        write_json(stage / 'observations.json', records)
        artifacts = {k: {'path': rel, 'sha256': file_hash(stage / rel)} for k, rel in paths.items()}
        if checkpoint_dir is not None and any(artifacts[key]['sha256'] != provisional_hashes[name] for key, name in
                                               [('validation_predictor', 'predictor.json'), ('validation_blocks', 'blocks.npz')]):
            raise ValueError('Validation calibration changed before publication')
        manifest = {'schema_version': 2, 'kind': 'calibration', 'purpose': profile, 'dataset_id': dataset_id,
                    'status': 'succeeded', 'artifacts': artifacts, 'profile': plan, 'profile_hash': fingerprint(plan),
                    'selection_hash': artifacts['selection']['sha256'], 'calibration_hash': artifacts['predictor']['sha256'],
                    'block_count': len(final.load_innovations), 'calibration_key': final.key.fingerprint, **dataset, **hashes}
        write_json(stage / 'manifest.json', manifest)
    return manifest
