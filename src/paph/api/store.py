"""Read-only index of CLI and worker publications; no registration database required."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import wraps
import logging
from math import isfinite
from pathlib import Path
from threading import RLock
from zipfile import BadZipFile

import numpy as np

from paph.api import trace as replay
from paph.api.downloads import File, artifact_key, bundle, identifier, manifest_file, members, require, signature
from paph.api.errors import ApiError
from paph.config import ExperimentConfig
from paph.io import read_json


_INVALID = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, EOFError, BadZipFile)
_CAL_HASHES = {'manifest.json': 'calibration_manifest_hash', 'selection.json': 'selection_hash',
               'predictor.json': 'calibration_hash'}
logger = logging.getLogger(__name__)
_DISPLAY_AXES = ('terminal_ids', 'site_ids', 'sat_ids', 'gateway_ids')


def _public(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError:
            raise
        except _INVALID as exc:
            logger.warning('invalid published result: %s', exc)
            raise ApiError(409, 'invalid_result', '已发布文件不完整或未通过校验。') from exc
    return wrapped


def _axis(ids):
    require(isinstance(ids, list) and len(set(ids)) == len(ids))
    for item in ids:
        identifier(item)
    return ids


@dataclass(slots=True)
class Record:
    manifest: File
    doc: dict
    files: dict[str, File]
    item: dict
    cfg: ExperimentConfig | None = None
    children: list[Record] = field(default_factory=list)
    calibration: tuple[File, ...] = ()
    parent: Record | None = field(default=None, repr=False)

    def entries(self, prefix=''):
        for f in (self.manifest, *self.files.values()):
            yield prefix + f.rel, f

    def bundle_entries(self):
        benchmark = self if self.doc['kind'] == 'benchmark' else self.parent
        if benchmark is None:
            require(self.doc['kind'] == 'run' and self.doc['calibration_scope'] != 'benchmark')
            yield from self.entries()
            return
        if self is benchmark:
            yield from benchmark.entries()
        else:
            yield 'manifest.json', benchmark.manifest
        for f in benchmark.calibration:
            yield 'calibration/' + f.rel, f
        for child in benchmark.children if self is benchmark else (self,):
            yield from child.entries('cases/' + child.doc['case_id'] + '/')


def _open(root, kind):
    mf = manifest_file(root)
    doc = read_json(mf.checked())
    require(doc['schema_version'] == 2 and doc['kind'] == kind and doc['status'] in ('succeeded', 'incomplete'))
    identifier(doc[kind + '_id'])
    return mf, doc, members(root, doc['artifacts'])


def _keys(files):
    return ['manifest', *sorted(files), 'bundle']


def _calibration(root, doc):
    require(doc.get('calibration', 'calibration/manifest.json') == 'calibration/manifest.json')
    mf = manifest_file(root / 'calibration')
    meta = read_json(mf.checked())
    files = {f.rel: f for f in members(mf.root, meta['artifacts']).values()}
    files[mf.rel] = mf
    for name, key in _CAL_HASHES.items():
        require(files[name].sha == doc[key])
    require(meta['calibration_hash'] == doc['calibration_hash'] and meta['selection_hash'] == doc['selection_hash'])
    predictor = read_json(files['predictor.json'].checked())
    require(files['blocks.npz'].sha == predictor['predictor']['blocks_sha256'])
    return tuple(files.values())


def _run(root, bench=None):
    mf, doc, files = _open(root, 'run')
    case = identifier(doc['case_id'])
    policies = _axis(doc['policy_ids'])
    require(policies and set(doc['policies']) == set(policies))
    for p, info in doc['policies'].items():
        if info['status'] == 'failed':
            identifier(info['error'])
            continue
        require(info['status'] == 'succeeded')
        for key in ('trace', 'events', 'summary', 'timing'):
            require(files[f'{key}:{p}'].rel == info[key])
    failed = any(doc['policies'][p]['status'] == 'failed' for p in policies)
    require((doc['status'] == 'incomplete') == failed)
    for key in ('config', 'exogenous', *(('policy_configs',) if 'policy_configs' in doc else ())):
        require(files[key].rel == doc[key])
    raw = read_json(files['config'].checked())
    dataset = raw['constellation']['dataset_path']
    if dataset is not None:
        frozen = files['dataset_manifest']
        require(frozen.rel == dataset)
        for key, f in members(frozen.path().parent, read_json(frozen.checked())['artifacts']).items():
            archived = files['dataset:' + key]
            require(archived.path() == f.path() and archived.sha == f.sha)
    if 'policy_configs' in doc:
        overrides = read_json(files['policy_configs'].checked())
        require(overrides.keys() <= set(policies))
        for data in overrides.values():
            require(data['constellation']['dataset_path'] == dataset)
            ExperimentConfig.model_validate(data)
    cfg = ExperimentConfig.model_validate(raw)
    axes = doc['axes']
    for key, values in [('terminal_ids', cfg.terminals), ('site_ids', cfg.sites), ('gateway_ids', cfg.gateways)]:
        require(axes[key] == [v.id for v in values])
    require(set(_axis(axes['sat_ids'])) <= set(_axis(axes['full_sat_ids'])))
    # Verify the small label arrays at discovery, not the much larger numeric
    # payload. A permuted ID axis would otherwise silently show a different UE
    # or satellite for a perfectly valid array index. Full file integrity is
    # checked on the first data read and on export.
    with np.load(files['exogenous'].path(), allow_pickle=False) as raw_axes:
        for key in (*_DISPLAY_AXES, 'full_sat_ids'):
            encoded = raw_axes[key]
            require(encoded.ndim == 2 and encoded.dtype == np.uint8)
            require([row.tobytes().rstrip(b'\0').decode('ascii') for row in encoded] == axes[key])
        gather = raw_axes['sat_gather']
        require(gather.ndim == 1 and gather.dtype.kind in 'iu' and np.all(gather >= 0))
        require([axes['full_sat_ids'][i] for i in gather] == axes['sat_ids'])
    require((doc['seed'], doc['terminal_count'], doc['scenario_id'], doc['orbit_dataset_id']) ==
            (cfg.seed, len(cfg.terminals), cfg.scenario_id, cfg.orbit_dataset_id))
    scope = doc['calibration_scope']
    if bench is not None:
        require(scope == 'benchmark' and root == bench.manifest.root / 'cases' / case)
        require(all(doc[key] == bench.doc[key] for key in _CAL_HASHES.values()))
    elif scope == 'run':
        for name in (*_CAL_HASHES, 'blocks.npz'):
            f = files['calibration:' + name]
            require(f.rel == 'calibration/' + name and (name not in _CAL_HASHES or f.sha == doc[_CAL_HASHES[name]]))
        meta = read_json(files['calibration:manifest.json'].checked())
        require(meta['selection_hash'] == doc['selection_hash'] and meta['calibration_hash'] == doc['calibration_hash'])
        predictor = read_json(files['calibration:predictor.json'].checked())
        require(files['calibration:blocks.npz'].sha == predictor['predictor']['blocks_sha256'])
        # Standalone runs archive only frozen inputs, not training observations.
        for entry in meta['artifacts'].values():
            rel = entry['path']
            for part in rel.split('/'):
                identifier(part)
            if 'calibration:' + rel in files:
                require(files['calibration:' + rel].sha == entry['sha256'])
    else:
        require(scope is None and all(doc[key] is None for key in _CAL_HASHES.values()))
    require(isinstance(doc['code_hash'], str) and len(doc['code_hash']) == 64
            and all(c in '0123456789abcdef' for c in doc['code_hash']))
    wall = doc.get('wall_time_s')
    require(wall is None or (type(wall) in (int, float) and isfinite(wall) and wall >= 0))
    item = {k: doc[k] for k in ('run_id', 'policy_ids', 'scenario_id', 'orbit_dataset_id', 'seed', 'terminal_count', 'status')}
    item.update(duration_s=cfg.duration_s, benchmark_id=bench.item['benchmark_id'] if bench else None,
                created_at=datetime.fromtimestamp(mf.path().stat().st_mtime, UTC).isoformat(),
                progress=None, error='部分策略未完成。' if failed else None, wall_time_s=wall, artifacts=_keys(files))
    return Record(mf, doc, files, item, cfg, parent=bench)


def _benchmark(root):
    mf, doc, files = _open(root, 'benchmark')
    expected = set(_axis(doc['expected_case_ids']))
    refs = doc['case_manifests']
    require(refs.keys() <= expected and set(doc['case_manifest_hashes']) == set(refs))
    require(doc['status'] != 'succeeded' or expected == set(refs))
    profile = identifier(doc['profile'])
    key = 'scaling' if profile == 'scaling' else 'summary'
    require(key in doc['summary_artifacts'] and (profile == 'scaling' or expected))
    for name, entry in doc['summary_artifacts'].items():
        require(doc['artifacts'][name] == entry)
    item = {'benchmark_id': doc['benchmark_id'], 'profile': profile, 'status': doc['status'],
            'expected_case_count': len(expected), 'case_count': len(refs), 'cases': [], 'artifacts': _keys(files)}
    bench = Record(mf, doc, files, item, calibration=_calibration(root, doc))
    for case, rel in refs.items():
        require(rel == f'cases/{case}/manifest.json')
        run = _run(root / 'cases' / case, bench)
        require(run.manifest.sha == doc['case_manifest_hashes'][case] and run.doc['case_id'] == case)
        require(doc['status'] == 'incomplete' or run.doc['status'] == 'succeeded')
        bench.children.append(run)
        item['cases'].append({k: run.doc[k] for k in ('case_id', 'run_id', 'status', 'scenario_id', 'terminal_count')})
    require(len({r.doc['run_id'] for r in bench.children}) == len(bench.children))
    return bench


class ResultStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self._cache = {}
        self._runs = {}
        self._bench = {}
        self._lock = RLock()

    def refresh(self):
        with self._lock:
            cache = {}
            for folder, load in [('runs', _run), ('benchmarks', _benchmark)]:
                base = self.root / folder
                if not base.is_dir() or base.is_symlink():
                    continue
                for root in sorted(base.iterdir()):
                    if root.name.startswith('.') or root.is_symlink() or not root.is_dir():
                        continue
                    path = root / 'manifest.json'
                    if path.is_symlink() or not path.is_file():
                        continue
                    try:
                        stamp = signature(path)
                        old = self._cache.get(root)
                        cache[root] = old if old and old[0] == stamp else (stamp, load(root))
                    except _INVALID as exc:
                        logger.warning('ignoring invalid published manifest %s: %s', path, exc)
            self._cache = cache
            roots = [r for _, r in cache.values()]
            bench = [r for r in roots if r.doc['kind'] == 'benchmark']
            counts = Counter(r.item['benchmark_id'] for r in bench)
            self._bench = {r.item['benchmark_id']: r for r in bench if counts[r.item['benchmark_id']] == 1}
            runs = [r for r in roots if r.doc['kind'] == 'run']
            runs.extend(r for b in self._bench.values() for r in b.children)
            counts = Counter(r.item['run_id'] for r in runs)
            self._runs = {r.item['run_id']: r for r in runs if counts[r.item['run_id']] == 1}

    def runs(self):
        self.refresh()
        return [r.item for r in self._runs.values()]

    def benchmarks(self):
        self.refresh()
        return [r.item for r in self._bench.values()]

    def _record(self, kind, id, *, optional=False):
        try:
            identifier(id)
        except ValueError:
            raise ApiError(404, 'not_found', '结果不存在。') from None
        self.refresh()
        record = (self._runs if kind == 'run' else self._bench).get(id)
        if not optional and record is None:
            raise ApiError(404, 'not_found', '结果不存在。')
        return record

    def run(self, id):
        r = self._record('run', id, optional=True)
        return r.item if r else None

    def benchmark(self, id):
        r = self._record('benchmark', id, optional=True)
        return r.item if r else None

    @_public
    def summary(self, id):
        r = self._record('run', id)
        policies = {p: ({'status': 'succeeded', 'metrics': read_json(r.files['summary:' + p].checked())}
                        if info['status'] == 'succeeded' else {'status': 'failed', 'error': info['error']})
                    for p, info in r.doc['policies'].items()}
        return {'run': r.item, 'policies': policies, 'artifacts': r.item['artifacts'],
                'calibration_hash': r.doc['calibration_hash'], 'code_hash': r.doc['code_hash'],
                'axes': {k: r.doc['axes'][k] for k in _DISPLAY_AXES},
                'terminals': [{'id': v.id, 'site_id': v.site_id} for v in r.cfg.terminals]}

    @_public
    def benchmark_summary(self, id):
        b = self._record('benchmark', id)
        key = 'scaling' if b.doc['profile'] == 'scaling' else 'summary'
        return read_json(b.files[key].checked()) | {'benchmark': b.item}

    def _selection(self, id, policy_id, terminal_id):
        r = self._record('run', id)
        if policy_id not in r.doc['policies']:
            raise ApiError(404, 'unknown_policy', '此实验没有该策略。')
        if terminal_id is not None and terminal_id not in r.doc['axes']['terminal_ids']:
            raise ApiError(404, 'unknown_terminal', '此实验没有该终端。')
        if r.doc['policies'][policy_id]['status'] != 'succeeded':
            raise ApiError(409, 'policy_failed', '该策略未生成可用结果。')
        return r

    @_public
    def trace(self, id, policy_id, terminal_id=None, from_s=0., to_s=None, max_points=400, at_s=None):
        r = self._selection(id, policy_id, terminal_id)
        lo, hi = replay.window(r.cfg.duration_s, from_s, to_s)
        at = lo if at_s is None else at_s
        if not (1 <= max_points <= 2000 and lo <= at <= hi):
            raise ApiError(422, 'invalid_trace_window', '采样数或回放时间不在请求范围内。')
        return replay.project(r.files['trace:' + policy_id], r.files['events:' + policy_id], r.files['exogenous'],
                              r.cfg, r.doc['axes'], policy_id, terminal_id, lo, hi, max_points, at)

    @_public
    def events(self, id, policy_id, terminal_id=None, after=0, limit=100, from_s=None, to_s=None, type=None):
        r = self._selection(id, policy_id, terminal_id)
        lo, hi = replay.window(r.cfg.duration_s, from_s, to_s)
        if not (0 <= after and 1 <= limit <= 500):
            raise ApiError(422, 'invalid_page', '事件页范围无效。')
        return replay.event_page(r.files['events:' + policy_id], terminal_id, after, limit, lo, hi, type)

    def archive_files(self, kind, id):
        """The same whitelist as the HTTP ZIP, without materializing an intermediate archive."""
        if kind not in ('run', 'benchmark'):
            raise ValueError('Invalid publication kind')
        return self._record(kind, id).bundle_entries()

    @_public
    def artifact(self, kind, id, key):
        if kind not in ('run', 'benchmark'):
            raise ApiError(404, 'not_found', '结果不存在。')
        r = self._record(kind, id)
        if key not in r.item['artifacts']:
            raise ApiError(404, 'unknown_artifact', '文件不在清单内。')
        artifact_key(key)
        if key == 'bundle':
            return bundle(r.bundle_entries()), f'{kind}-{id}.zip', True
        f = r.manifest if key == 'manifest' else r.files[key]
        path = f.checked()
        return path, path.name, False
