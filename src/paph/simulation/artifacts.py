"""Persist one shared world and its policy records; verify without invoking a solver."""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
import csv
from dataclasses import fields
from importlib import metadata, resources
import json
import os
from hashlib import sha256
from heapq import merge
from math import isfinite
from pathlib import Path
import platform
import re
import shutil
from tempfile import TemporaryDirectory

import numpy as np

from paph.config import ExperimentConfig
from paph.environment.scenario import ScenarioWorld
from paph.io import canonical, file_hash, fingerprint, member, read_json, write_json
from paph.simulation.metrics import summarize
from paph.simulation.types import SimulationResult, Trace


_AXIS = ('terminal_ids', 'site_ids', 'sat_ids', 'full_sat_ids', 'gateway_ids')
_CALIBRATION = ('manifest.json', 'selection.json', 'predictor.json', 'blocks.npz')
_POLICY_FILES = {'trace': 'trace.npz', 'events': 'events.jsonl', 'summary': 'summary.json', 'timing': 'timing.csv'}
_TIMING = ('time_s', 'prediction_ms', 'selection_ms', 'admission_ms', 'decision_ms')
_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*\Z')


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError('Invalid identifier')
    return value


def provenance() -> dict:
    # Fingerprint the installed numerical pipeline. HTTP routes and report layouts
    # may change without changing any decision, input, metric or benchmark definition.
    root = resources.files('paph')
    code = {}

    numerical = {'benchmark', 'environment', 'execution', 'planning', 'policies', 'resources',
                 'simulation', 'config.py', 'io.py'}
    def visit(directory, prefix):
        for item in directory.iterdir():
            if not prefix and item.name not in numerical:
                continue
            name = prefix + item.name
            if item.is_dir() and item.name != '__pycache__':
                visit(item, name + '/')
            elif item.is_file() and item.name.endswith(('.py', '.yaml')):
                code[name] = sha256(item.read_bytes()).hexdigest()

    visit(root, '')
    versions = {}
    for name in ('paph-leo-handover-sim', 'numpy', 'scipy', 'PyYAML', 'pydantic', 'matplotlib', 'pandas',
                 'skyfield', 'sgp4'):
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    return {'code_hash': fingerprint(code), 'code_scope': sorted(numerical),
            'dependencies': versions, 'dependency_hash': fingerprint(versions),
            'environment': {'python': platform.python_version(), 'implementation': platform.python_implementation(),
                            'system': platform.system(), 'release': platform.release(), 'machine': platform.machine(),
                            'threads': {k: os.environ.get(k) for k in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS',
                                                                      'MKL_NUM_THREADS')}}}


def _ids(values: Sequence[str]) -> np.ndarray:
    # Keep the archive numeric (including empty compact satellite axes); labels are also in the manifest.
    encoded = [v.encode('utf-8') for v in values]
    columns = max((len(v) for v in encoded), default=1)
    return np.asarray(encoded, dtype=f'S{columns}').view(np.uint8).reshape(len(values), columns)


def _numeric_npz(path: Path, arrays: Mapping[str, np.ndarray]) -> None:
    if any(v.dtype.kind not in 'biuf' for v in arrays.values()):
        raise ValueError('Run archives must contain real numeric arrays')
    np.savez_compressed(path, **arrays)


def _add(root: Path, manifest: dict, key: str, rel: str) -> None:
    manifest['artifacts'][key] = {'path': rel, 'sha256': file_hash(member(root, rel))}


def _save_dataset(stage: Path, manifest: dict, path: Path) -> str:
    # A frozen orbit manifest and all its whitelisted files retain their relative layout.
    document = read_json(path)
    dest = stage / 'dataset'
    dest.mkdir()
    artifacts = document['artifacts']
    for key, entry in artifacts.items():
        rel = entry['path']
        src = member(path.parent, rel)
        if rel == path.name or file_hash(src) != entry['sha256']:
            raise ValueError('Invalid frozen orbit dataset artifact')
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
        _add(stage, manifest, 'dataset:' + key, 'dataset/' + rel)
    rel = 'dataset/' + path.name
    shutil.copyfile(path, stage / rel)
    _add(stage, manifest, 'dataset_manifest', rel)
    return rel


def _config_data(cfg: ExperimentConfig, dataset: str | None) -> dict:
    data = cfg.model_dump(mode='json')
    data['constellation']['dataset_path'] = dataset
    return data


def _calibration_hashes(source: Path, *, checked: dict[str, str] | None = None,
                        complete: bool = False) -> dict[str, str]:
    hashes = checked if checked is not None else {name: file_hash(member(source, name)) for name in _CALIBRATION}
    meta = read_json(member(source, 'manifest.json'))
    for entry in meta['artifacts'].values():
        rel = entry['path']
        if rel in hashes:
            digest = hashes[rel]
        elif complete:
            digest = file_hash(member(source, rel))
        else:
            # Standalone runs need the three frozen payloads, not all raw training observations.
            continue
        if digest != entry['sha256']:
            raise ValueError('Calibration artifact SHA-256 mismatch')
    predictor = read_json(member(source, 'predictor.json'))
    if (hashes['predictor.json'] != meta['calibration_hash'] or hashes['selection.json'] != meta['selection_hash']
            or hashes['blocks.npz'] != predictor['predictor']['blocks_sha256']):
        raise ValueError('Calibration fingerprint mismatch')
    return hashes


def start_run(stage: Path, cfg: ExperimentConfig, world: ScenarioWorld, policy_ids: Sequence[str], *,
              run_id: str, case_id: str, calibration: Path | None, policy_configs: Mapping[str, ExperimentConfig],
              shared_calibration: bool) -> dict:
    """Write inputs into an empty private publication stage; no absolute input paths are serialized."""
    if any(stage.iterdir()):
        raise FileExistsError('Run stage is not empty')
    geometry = world.geometry
    axes = {name: list(getattr(world if name == 'terminal_ids' else geometry, name)) for name in _AXIS}
    manifest = {'schema_version': 2, 'kind': 'run', 'run_id': _identifier(run_id), 'case_id': _identifier(case_id),
                'scenario_id': cfg.scenario_id, 'seed': cfg.seed, 'terminal_count': len(world.terminal_ids),
                'policy_ids': [_identifier(p) for p in policy_ids], 'policies': {}, 'artifacts': {},
                'config': 'config.json', 'exogenous': 'exogenous.npz', 'axes': axes,
                'orbit_dataset_id': cfg.orbit_dataset_id, 'orbit_fingerprint': geometry.orbit_fingerprint,
                'propagation_error_count': geometry.propagation_error_count,
                'calibration_scope': None, 'calibration_hash': None, 'selection_hash': None,
                'calibration_manifest_hash': None, **provenance()}
    dataset = cfg.constellation.dataset_path
    local_dataset = _save_dataset(stage, manifest, dataset) if dataset is not None else None
    write_json(stage / manifest['config'], _config_data(cfg, local_dataset))
    _add(stage, manifest, 'config', manifest['config'])
    overrides = {p: _config_data(v, local_dataset) for p, v in policy_configs.items() if v != cfg}
    if overrides:
        manifest['policy_configs'] = 'policy_configs.json'
        write_json(stage / manifest['policy_configs'], overrides)
        _add(stage, manifest, 'policy_configs', manifest['policy_configs'])
    arrays = {f.name: value for obj in (geometry, world) for f in fields(obj)
              if isinstance(value := getattr(obj, f.name), np.ndarray)}
    arrays.update((k, _ids(v)) for k, v in axes.items())
    _numeric_npz(stage / manifest['exogenous'], arrays)
    _add(stage, manifest, 'exogenous', manifest['exogenous'])
    if calibration is not None:
        if shared_calibration:
            source = calibration
        else:
            source = stage / 'calibration'
            source.mkdir()
            for name in _CALIBRATION:
                shutil.copyfile(member(calibration, name), source / name)
        hashes = _calibration_hashes(source)
        if not shared_calibration:
            manifest['artifacts'].update({'calibration:' + name: {'path': 'calibration/' + name, 'sha256': digest}
                                          for name, digest in hashes.items()})
        manifest.update(calibration_scope='benchmark' if shared_calibration else 'run',
                        calibration_manifest_hash=hashes['manifest.json'], calibration_hash=hashes['predictor.json'],
                        selection_hash=hashes['selection.json'])
    return manifest


def _planning_summary(events: Sequence[dict], timing: Sequence[dict]) -> dict:
    diagnostics = [e['diagnostics'] for e in events if e['type'] == 'decision']
    if len(diagnostics) != len(timing):
        raise ValueError('Decision and timing records do not match')
    stage_status = Counter(str(s['status']) for d in diagnostics for s in d.get('stages', ()))
    planning = [(float(t['prediction_ms']) + float(t['selection_ms'])) / 1000 for t in timing]
    return {'decision_count': len(diagnostics), 'planning_p95_s': float(np.quantile(planning, 0.95)) if planning else None,
            'solver_fallback_count': sum(bool(d.get('fallback_used')) for d in diagnostics),
            'solver_limit_count': sum(any(s['status'] == 1 for s in d.get('stages', ())) for d in diagnostics),
            'solver_stage_status_counts': dict(stage_status)}


def write_policy(stage: Path, manifest: dict, policy_id: str, result: SimulationResult) -> None:
    if policy_id not in manifest['policy_ids'] or policy_id in manifest['policies']:
        raise ValueError('Unknown or already recorded policy')
    prefix = 'policies/' + _identifier(policy_id) + '/'
    (stage / prefix).mkdir(parents=True)
    paths = {k: prefix + v for k, v in _POLICY_FILES.items()}
    _numeric_npz(stage / paths['trace'], result.trace.arrays())
    with (stage / paths['events']).open('wb') as stream:
        # Resource columns in the numeric trace are the authoritative ledger. Reference its
        # rows rather than duplicating every satellite/gateway vector in a JSON event.
        ledger = ({'type': 'resource_interval', 'time_s': float(start), 'end_s': float(end), 'trace_row': i}
                  for i, (start, end) in enumerate(zip(result.trace.start_s, result.trace.end_s, strict=True)))
        events = merge(result.events, ledger, key=lambda e: e['time_s'])
        for i, event in enumerate(events, 1):
            stream.write(canonical({**event, 'event_id': i}) + b'\n')
    with (stage / paths['timing']).open('w', newline='', encoding='utf-8') as stream:
        columns = sorted({key for row in result.timing for key in row}.difference(_TIMING))
        writer = csv.DictWriter(stream, [*_TIMING, *columns])
        writer.writeheader()
        writer.writerows(result.timing)
    write_json(stage / paths['summary'], {**result.summary, **_planning_summary(result.events, result.timing)})
    for key, rel in paths.items():
        _add(stage, manifest, key + ':' + policy_id, rel)
    manifest['policies'][policy_id] = {'status': 'succeeded', **paths}


def finish_run(stage: Path, manifest: dict) -> None:
    if (stage / 'manifest.json').exists():
        raise FileExistsError('Run already finalized')
    expected = manifest['policy_ids']
    if len(expected) != len(set(expected)) or set(expected) != set(manifest['policies']):
        raise ValueError('Every requested policy must have an outcome')
    statuses = {s['status'] for s in manifest['policies'].values()}
    if not statuses or not statuses <= {'succeeded', 'failed'}:
        raise ValueError('Invalid policy outcome')
    manifest['status'] = 'incomplete' if 'failed' in statuses else 'succeeded'
    write_json(stage / 'manifest.json', manifest)


def _checked_artifacts(root: Path, entries: dict) -> dict[str, Path]:
    paths = {}
    for key, entry in entries.items():
        path = member(root, entry['path'])
        if file_hash(path) != entry['sha256']:
            raise ValueError(f'Artifact SHA-256 mismatch: {key}')
        paths[key] = path
    return paths


def _ref(paths: dict, entries: dict, key: str, rel: str) -> Path:
    if key not in paths or entries[key]['path'] != rel:
        raise ValueError(f'Unlisted artifact reference: {key}')
    return paths[key]


def _load_config(data: dict, paths: dict, entries: dict) -> ExperimentConfig:
    constellation = data['constellation']
    rel = constellation['dataset_path']
    if rel is not None:
        frozen = _ref(paths, entries, 'dataset_manifest', rel)
        for key, entry in read_json(frozen)['artifacts'].items():
            archived = 'dataset:' + key
            if (member(frozen.parent, entry['path']) != paths[archived] or
                    entry['sha256'] != entries[archived]['sha256']):
                raise ValueError('Dataset manifest does not bind archived inputs')
        constellation['dataset_path'] = frozen
    return ExperimentConfig.model_validate(data)


def _read_events(path: Path) -> list[dict]:
    def finite(value):
        number = float(value)
        if not isfinite(number):
            raise ValueError('Non-finite number in policy events')
        return number

    events = []
    with path.open('rb') as stream:
        for event_id, line in enumerate(stream, 1):
            event = json.loads(line, parse_constant=finite, parse_float=finite)
            if event['event_id'] != event_id:
                raise ValueError('Events not numbered consecutively')
            events.append(event)
    return events


def _equal_metric(actual, expected) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and actual.keys() == expected.keys() and all(
            _equal_metric(actual[k], e) for k, e in expected.items())
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(expected) == len(actual)
                and all(_equal_metric(a, e) for a, e in zip(actual, expected)))
    if isinstance(expected, float):
        return type(actual) in (float, int) and bool(np.isclose(actual, expected, rtol=1e-12, atol=1e-12))
    return type(actual) is type(expected) and actual == expected


def _equal_npz(original: Path, replayed: Path) -> None:
    with np.load(original, allow_pickle=False) as a, np.load(replayed, allow_pickle=False) as b:
        if set(a.files) != set(b.files):
            raise ValueError('Rerun changed archive fields')
        for key in a.files:
            x, y = a[key], b[key]
            if x.dtype != y.dtype or not np.array_equal(x, y, equal_nan=True):
                raise ValueError(f'Rerun changed numeric array: {key}')


def _replay(root, manifest, cfg, overrides, calibration):
    from paph.benchmark.cases import execute_case

    if any(c.planning.budget_mode != 'research' for c in (cfg, *overrides.values())):
        raise ValueError('Cannot rerun an interactive time-limited run')
    with TemporaryDirectory() as temporary:
        dest = Path(temporary) / 'replay'
        new = execute_case(cfg, manifest['policy_ids'], dest, calibration=calibration,
                           policy_configs=overrides, case_id=manifest['case_id'], shared_calibration=True)
        _equal_npz(member(root, manifest['exogenous']), member(dest, new['exogenous']))
        for p, saved in manifest['policies'].items():
            current = new['policies'][p]
            if (saved['status'], saved.get('error')) != (current['status'], current.get('error')):
                raise ValueError(f'Rerun changed policy outcome: {p}')
            if saved['status'] == 'succeeded':
                _equal_npz(member(root, saved['trace']), member(dest, current['trace']))
                # Event records contain simulation times, proposals and solver diagnostics; wall-clock
                # samples are kept in timing.csv. Compare the former, never the latter or run UUIDs.
                if manifest['artifacts']['events:' + p]['sha256'] != new['artifacts']['events:' + p]['sha256']:
                    if _read_events(member(root, saved['events'])) != _read_events(member(dest, current['events'])):
                        raise ValueError(f'Rerun changed decisions or execution events: {p}')


def _calibration_dir(root: Path) -> Path:
    path = (root / 'calibration').resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError('Invalid calibration directory')
    return path


def _check_calibration(root: Path, manifest: dict, cache: dict, *, checked=None, complete=False) -> None:
    if root not in cache:
        cache[root] = _calibration_hashes(root, checked=checked, complete=complete)
    hashes = cache[root]
    for key, name in [('calibration_hash', 'predictor.json'), ('selection_hash', 'selection.json'),
                      ('calibration_manifest_hash', 'manifest.json')]:
        if manifest.get(key) != hashes[name]:
            raise ValueError(f'Calibration binding mismatch: {key}')


def _check_run(root, manifest, rerun, cache):
    _identifier(manifest['run_id'])
    _identifier(manifest['case_id'])
    paths = _checked_artifacts(root, manifest['artifacts'])
    entries = manifest['artifacts']
    cfg = _load_config(read_json(_ref(paths, entries, 'config', manifest['config'])), paths, entries)
    if (cfg.seed, cfg.scenario_id, len(cfg.terminals), cfg.orbit_dataset_id) != (
            manifest['seed'], manifest['scenario_id'], manifest['terminal_count'], manifest['orbit_dataset_id']):
        raise ValueError('Manifest and resolved configuration disagree')
    overrides = {}
    if 'policy_configs' in manifest:
        overrides = {p: _load_config(c, paths, entries) for p, c in
                     read_json(_ref(paths, entries, 'policy_configs', manifest['policy_configs'])).items()}
    calibration = None
    checked = None
    scope = manifest['calibration_scope']
    if scope == 'run':
        for name in _CALIBRATION:
            _ref(paths, entries, 'calibration:' + name, 'calibration/' + name)
        calibration = _calibration_dir(root)
        checked = {name: entries['calibration:' + name]['sha256'] for name in _CALIBRATION}
    elif scope == 'benchmark':
        if root.parent.name != 'cases' or root.name != manifest['case_id']:
            raise ValueError('Shared calibration requires a registered benchmark case')
        bench_root = root.parent.parent
        bench = read_json(member(bench_root, 'manifest.json'))
        if (bench['kind'] != 'benchmark' or
            member(bench_root, bench['case_manifests'][manifest['case_id']]) != root / 'manifest.json'):
            raise ValueError('Invalid shared calibration scope')
        calibration = _calibration_dir(bench_root)
    elif scope is not None or any(manifest[k] is not None for k in
                                  ('calibration_hash', 'selection_hash', 'calibration_manifest_hash')):
        raise ValueError('Invalid calibration scope or hashes')
    if calibration is not None:
        _check_calibration(calibration, manifest, cache, checked=checked)
    axes = manifest['axes']
    exogenous = _ref(paths, entries, 'exogenous', manifest['exogenous'])
    with np.load(exogenous, allow_pickle=False) as raw:
        for name in _AXIS:
            if not np.array_equal(raw[name], _ids(axes[name])):
                raise ValueError(f'Saved ID axis mismatch: {name}')
    if any(axes[k] != [e.id for e in values] for k, values in [
            ('terminal_ids', cfg.terminals), ('site_ids', cfg.sites), ('gateway_ids', cfg.gateways)]):
        raise ValueError('Axis labels disagree with resolved configuration')
    policy_ids = [_identifier(p) for p in manifest['policy_ids']]
    if (not policy_ids or len(set(policy_ids)) != len(policy_ids) or set(policy_ids) != set(manifest['policies'])
            or not overrides.keys() <= set(policy_ids)):
        raise ValueError('Invalid policy registry')
    successes = 0
    for policy, record in manifest['policies'].items():
        if record['status'] == 'failed' and record.get('error'):
            continue
        if record['status'] != 'succeeded':
            raise ValueError('Invalid recorded policy outcome')
        data_paths = {k: _ref(paths, entries, k + ':' + policy, record[k]) for k in _POLICY_FILES}
        with np.load(data_paths['trace'], allow_pickle=False) as data:
            trace = Trace(**dict(data))
        events = _read_events(data_paths['events'])
        actual = summarize(trace, events, axes['terminal_ids'], axes['sat_ids'], axes['gateway_ids'])
        with data_paths['timing'].open(newline='', encoding='utf-8') as stream:
            actual.update(_planning_summary(events, list(csv.DictReader(stream))))
        if not _equal_metric(read_json(data_paths['summary']), actual):
            raise ValueError(f'Summary does not reproduce from trace/events/timing: {policy}')
        successes += 1
    status = 'succeeded' if successes == len(policy_ids) else 'incomplete'
    if manifest['status'] != status:
        raise ValueError('Invalid run completeness claim')
    if rerun:
        _replay(root, manifest, cfg, overrides, calibration)
    return successes


def verify(path: Path, *, rerun: bool = False) -> dict:
    """Check recorded outcomes, not a signature. An intact incomplete run is still incomplete."""
    root = Path(path).resolve(strict=True)
    manifest = read_json(member(root, 'manifest.json'))
    cache = {}
    if manifest['schema_version'] != 2:
        raise ValueError('Unsupported manifest schema version')
    kind, status = manifest['kind'], manifest['status']
    if status not in ('succeeded', 'incomplete'):
        raise ValueError('Invalid manifest status')
    if kind == 'run':
        runs = 1
        successes = _check_run(root, manifest, rerun, cache)
    elif kind == 'benchmark':
        scaling = manifest['profile'] == 'scaling'
        if scaling and rerun:
            raise ValueError('Timing-only scaling measurements cannot be rerun as simulation cases')
        paths = _checked_artifacts(root, manifest['artifacts'])
        if not manifest['summary_artifacts']:
            raise ValueError('Missing benchmark summary artifacts')
        for key, entry in manifest['summary_artifacts'].items():
            _ref(paths, manifest['artifacts'], key, entry['path'])
            if manifest['artifacts'][key] != entry:
                raise ValueError('Conflicting benchmark artifact hashes')
        _check_calibration(_calibration_dir(root), manifest, cache, complete=True)
        expected = [_identifier(i) for i in manifest['expected_case_ids']]
        cases = manifest['case_manifests']
        if (len(expected) != len(set(expected)) or not cases.keys() <= set(expected) or
            (status == 'succeeded' and set(expected) != set(cases)) or (not expected and not scaling)):
            raise ValueError('Invalid benchmark case registry or completeness claim')
        runs, successes = len(cases), 0
        for case, rel in cases.items():
            if rel != f'cases/{case}/manifest.json':
                raise ValueError('Invalid case manifest path')
            child = member(root, rel)
            if manifest['case_manifest_hashes'][case] != file_hash(child):
                raise ValueError('Case manifest SHA-256 mismatch')
            record = read_json(child)
            if (record['schema_version'] != 2 or record['kind'] != 'run' or record['case_id'] != case or
                    (status == 'succeeded' and record['status'] != 'succeeded') or
                    any(record[k] != manifest[k] for k in ('selection_hash', 'calibration_hash',
                                                            'calibration_manifest_hash'))):
                raise ValueError('Case manifest does not match benchmark registry')
            successes += _check_run(child.parent, record, rerun, cache)
    else:
        raise ValueError('Unsupported manifest kind')
    return {'kind': kind, 'status': status, 'verified': True, 'rerun': rerun,
            'run_count': runs, 'policy_count': successes}
