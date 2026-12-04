"""Execute the preregistered case matrix against one immutable calibration package."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from importlib.resources import as_file, files
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from paph.benchmark.calibrate import (apply_selection, checked_bundle, dataset_input, ordered_map,
                                     paired_phases, shuffled, study_design)
from paph.config import scenario_config
from paph.io import file_hash, fingerprint, member, publication, read_json, write_json


@dataclass(frozen=True, slots=True)
class CaseSpec:
    case_id: str
    scenario_id: str
    seed: int
    phase_s: float
    duration_s: float
    terminal_count: int
    variant: str
    policy_ids: tuple[str, ...]
    overrides: dict

    def design(self) -> dict:
        return {'scenario_id': self.scenario_id, 'seed': self.seed, 'phase_s': self.phase_s,
                'duration_s': self.duration_s, 'terminal_count': self.terminal_count, 'variant': self.variant,
                'policy_ids': list(self.policy_ids), 'overrides': self.overrides}


def _profile(profile):
    plans = study_design()['benchmarks']
    if profile not in plans:
        raise ValueError(f'Unknown benchmark profile: {profile}')
    return plans[profile]


def case_specs(profile: str) -> tuple[CaseSpec, ...]:
    specs = []
    for group in _profile(profile).get('cases', []):
        for scenario in group['scenarios']:
            for seed, phase in paired_phases(group):
                for variant, overrides in group['variants'].items():
                    case_id = f'{scenario}-{seed}-{variant}'
                    order = shuffled(group['policies'], 'benchmark', profile, case_id)
                    specs.append(CaseSpec(case_id, scenario, seed, phase, group['duration_s'],
                                          group['terminal_count'], variant, order, overrides))
    if len({s.case_id for s in specs}) != len(specs):
        raise ValueError('Duplicate benchmark case ID')
    return tuple(specs)


def _configs(spec, selected, dataset_path, dataset):
    # Execution ablations affect all policies in the shared world. Planner ablations
    # are applied *after* the frozen selection, otherwise q=0.5 could be overwritten.
    data = {'duration_s': spec.duration_s, 'phase_s': spec.phase_s, 'seed': spec.seed,
            **{k: v for k, v in spec.overrides.items() if k != 'planning'}}
    if dataset_path is not None:
        data.update(orbit_dataset_id=dataset['dataset_id'], constellation={'dataset_path': dataset_path})
    cfg = scenario_config(spec.scenario_id, terminal_count=spec.terminal_count, overrides=data)
    policy_configs = {}
    for policy in spec.policy_ids:
        effective = apply_selection(cfg, policy, selected)
        if 'planning' in spec.overrides:
            options = effective.planning.model_dump() | spec.overrides['planning']
            effective = effective.model_copy(update={'planning': type(effective.planning).model_validate(options)})
        policy_configs[policy] = effective
    return cfg, policy_configs


def _case(task, *, stage, cache, shared, checkpoints, bindings):
    from paph.benchmark.cases import execute_case
    spec, cfg, configs = task
    cid = spec.case_id
    root = stage / 'cases' / cid
    execute = partial(execute_case, cfg, spec.policy_ids, calibration=shared, policy_configs=configs,
                      case_id=cid, cache_dir=cache, shared_calibration=True)
    if checkpoints is None:
        outcome = execute(output=root)
        return cid, file_hash(root / 'manifest.json'), outcome['status']

    with checkpoints.worker_lease():
        source = checkpoints.retained(cid)
        fresh = source is None
        if fresh:
            source = checkpoints.scratch / cid
            source.mkdir()
            outcome = execute(output=source / 'run')
            if outcome['status'] != 'succeeded':
                return cid, None, outcome['status']
        expected = {'schema_version': 2, 'kind': 'run', 'status': 'succeeded', 'case_id': cid,
                    'scenario_id': spec.scenario_id, 'seed': spec.seed, 'terminal_count': spec.terminal_count,
                    'policy_ids': list(spec.policy_ids), 'calibration_scope': 'benchmark',
                    'orbit_dataset_id': cfg.orbit_dataset_id, **bindings['run']}
        digest = checkpoints.publish_case(cid, source, root, expected, bindings['configs'][cid],
                                          bindings['dataset'].get('dataset_manifest_hash'), fresh=fresh)
        return cid, digest, 'succeeded'


def _effective_hash(cfg, configs):
    from paph.simulation.artifacts import _config_data
    dataset = cfg.constellation.dataset_path
    local = f'dataset/{dataset.name}' if dataset is not None else None
    return fingerprint([_config_data(cfg, local), {p: _config_data(v, local) for p, v in configs.items() if v != cfg}])


def _stage_bundle(source, destination):
    destination.mkdir()
    shutil.copyfile(member(source, 'manifest.json'), destination / 'manifest.json')
    document = read_json(destination / 'manifest.json')
    for entry in document['artifacts'].values():
        rel = entry['path']
        src = member(source, rel)
        target = destination / rel
        if target.exists():
            raise ValueError('Duplicate calibration artifact path')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)


def benchmark(profile: str, output: Path, *, calibration: Path | None = None,
              dataset_path: Path | None = None, checkpoint_dir: Path | None = None) -> dict:
    from paph.simulation.artifacts import _identifier, provenance
    plan = _profile(profile)
    if checkpoint_dir is not None and profile == 'scaling':
        raise ValueError('Scaling is one timing sweep; it does not accept --checkpoint-dir')
    path, dataset = dataset_input(profile, dataset_path)
    if profile != 'smoke' and calibration is None:
        raise ValueError(f'{profile} requires an explicit {plan["purpose"]} calibration package')
    with ExitStack() as stack:
        if profile == 'smoke':
            fixture = stack.enter_context(as_file(files('paph').joinpath('resources', 'fixtures', 'calibration')))
            if calibration is not None and file_hash(member(Path(calibration), 'manifest.json')) != file_hash(fixture / 'manifest.json'):
                raise ValueError('Smoke requires the packaged fixture calibration')
            calibration = fixture if calibration is None else calibration
        calibration = Path(calibration).resolve(strict=True)
        if checkpoint_dir is not None:
            checkpoint_dir = Path(checkpoint_dir).expanduser()
            if checkpoint_dir.is_symlink():
                raise ValueError('Symlink in benchmark checkpoint directory')
            checkpoint_dir = checkpoint_dir.resolve()
            inputs = (calibration,) if path is None else (calibration, path.parent)
            for tree in (Path(output).resolve(), *inputs):
                if checkpoint_dir.is_relative_to(tree) or tree.is_relative_to(checkpoint_dir):
                    raise ValueError('Checkpoint, input and output directories must be disjoint')
        stage = stack.enter_context(publication(Path(output)))
        if checkpoint_dir is None:
            shared = stage / 'calibration'
            _stage_bundle(calibration, shared)
        else:
            shared = calibration
        meta, selected = checked_bundle(shared, purpose=plan['purpose'],
                                        dataset_id=dataset.get('dataset_id', plan.get('dataset_id')),
                                        dataset_hash=dataset.get('dataset_manifest_hash'))
        specs = case_specs(profile)
        for spec in specs:
            _identifier(spec.case_id)
        runtime = provenance()
        manifest = {'schema_version': 2, 'kind': 'benchmark', 'benchmark_id': str(uuid4()),
                    'profile': profile, 'profile_hash': fingerprint(plan), 'profile_config': plan,
                    'status': 'incomplete', 'expected_case_ids': [s.case_id for s in specs],
                    'case_manifests': {}, 'case_manifest_hashes': {}, 'case_design': {s.case_id: s.design() for s in specs},
                    'summary_artifacts': {}, 'artifacts': {}, 'calibration': 'calibration/manifest.json',
                    'calibration_hash': meta['calibration_hash'], 'selection_hash': meta['selection_hash'],
                    'calibration_manifest_hash': file_hash(shared / 'manifest.json'),
                    'dataset_id': meta['dataset_id'], 'strongest_baseline': selected.get('strongest_baseline'),
                    **dataset, **runtime}
        write_json(stage / 'manifest.json', manifest)
        if profile == 'scaling':
            from paph.benchmark.scaling import run_scaling
            run_scaling(stage, shared, plan | {'risk_quantile': selected['policies']['risk_aware_mpc']['risk_quantile']})
            artifacts = {k: {'path': f, 'sha256': file_hash(stage / f)} for k, f in
                         [('scaling', 'scaling.json'), ('scaling_samples', 'scaling_samples.csv')]}
            manifest.update(artifacts=artifacts, summary_artifacts=artifacts, status='succeeded')
            write_json(stage / 'manifest.json', manifest)
        else:
            from paph.benchmark.statistics import summarize_benchmark
            tasks = [(s, *_configs(s, selected, path, dataset)) for s in specs]
            checkpoints = bindings = None
            scratch = stage
            if checkpoint_dir is not None:
                from paph.benchmark.case_checkpoints import CaseCheckpoints
                bindings = {'run': {**runtime, **{k: manifest[k] for k in
                            ('calibration_hash', 'selection_hash', 'calibration_manifest_hash')}},
                            'dataset': dataset, 'configs': {s.case_id: _effective_hash(c, cs) for s, c, cs in tasks}}
                lock = Path('uv.lock')
                context = {'schema_version': 1, 'kind': 'benchmark_cases', 'profile': profile,
                           'plan': plan, 'settings': study_design()['settings'], 'case_design': manifest['case_design'],
                           'case_order': manifest['expected_case_ids'], **bindings,
                           'uv_lock_sha256': file_hash(lock) if lock.is_file() else None,
                           'case_workers': int(os.environ.get('PAPH_JOBS', '1')),
                           'thread_settings': {k: os.environ.get(k) for k in
                               ('BLIS_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS', 'OMP_DYNAMIC', 'MKL_DYNAMIC')}}
                checkpoints = stack.enter_context(CaseCheckpoints.open(checkpoint_dir, context))
                scratch = checkpoints.scratch
                shared = scratch / 'calibration'
                _stage_bundle(calibration, shared)
                snapshot = checked_bundle(shared, purpose=plan['purpose'], dataset_id=meta['dataset_id'],
                                          dataset_hash=dataset.get('dataset_manifest_hash'))
                if snapshot != (meta, selected) or file_hash(shared / 'manifest.json') != manifest['calibration_manifest_hash']:
                    raise ValueError('Calibration changed while staging the benchmark')
            with TemporaryDirectory(dir=scratch) as cache:
                worker = partial(_case, stage=stage, cache=Path(cache), shared=shared,
                                 checkpoints=checkpoints, bindings=bindings)
                status = 'succeeded'
                for cid, digest, case_status in ordered_map(worker, tasks):
                    manifest['case_manifests'][cid] = f'cases/{cid}/manifest.json'
                    manifest['case_manifest_hashes'][cid] = digest
                    if case_status != 'succeeded':
                        status = 'incomplete'
            if checkpoints is not None:
                if status != 'succeeded':
                    raise ValueError('Benchmark case failed; successful cases retained for the next attempt')
                shutil.move(shared, stage / 'calibration')
            manifest['status'] = status
            write_json(stage / 'manifest.json', manifest)
            summarize_benchmark(stage)
            manifest = read_json(stage / 'manifest.json')
            if checkpoints is not None and manifest['status'] != 'succeeded':
                raise ValueError('Cannot publish an incomplete checkpointed benchmark')
    return manifest
