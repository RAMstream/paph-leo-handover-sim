"""Cloud supervisor evidence. A dispatch binding is not a completed stage receipt."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from tempfile import NamedTemporaryFile
from uuid import UUID
from zipfile import ZipFile


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(data):
    return sha256(json.dumps(data, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def put(path, record):
    with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        try:
            json.dump(record, f, allow_nan=False, sort_keys=True)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(f.name).unlink(missing_ok=True)


def attempt_receipt(attempt, stage, status, **fields):
    path = attempt / 'checkpoints' / (stage + '.receipt.json')
    path.parent.mkdir(exist_ok=True)
    require(not os.path.lexists(path), f'{stage}: attempt receipt already exists')
    put(path, dict(schema_version=1, stage=stage, status=status, recorded_at=utc(), **fields))


class StageLedger:
    """Used only under the project writer lock. All receipts require fresh evidence to accept."""
    def __init__(self, ledger, attempt, resume):
        self.ledger, self.attempt, self.resume = ledger, attempt, resume
        (ledger / 'stages').mkdir(exist_ok=True)

    def begin(self, stage, inputs, *, published=None):
        from paph.io import read_json

        binding = self.ledger / (stage + '.json')
        receipt = self.ledger / 'stages' / (stage + '.receipt.json')
        if os.path.lexists(binding):
            require(self.resume and not binding.is_symlink() and read_json(binding) == inputs,
                    f'{stage}: producer/input binding mismatch or --resume missing')
        else:
            require(not published and not os.path.lexists(receipt) and not os.path.lexists(self.ledger / 'work' / stage),
                    f'{stage}: missing producer/input binding')
            put(binding, inputs)
        previous = None
        if os.path.lexists(receipt):
            require(published is not False and not receipt.is_symlink(), f'{stage}: checkpoint output missing or invalid')
            previous = read_json(receipt)
            checksum = previous.pop('sha256')
            require(checksum == digest(previous) and previous['schema_version'] == 1
                    and previous['status'] == 'succeeded' and previous['stage'] == stage
                    and previous['inputs'] == inputs, f'{stage}: damaged or mismatched stage receipt')
        return previous

    def finish(self, stage, inputs, evidence, previous):
        from paph.io import file_hash
        path = self.ledger / 'stages' / (stage + '.receipt.json')
        if previous is None:
            record = dict(schema_version=1, stage=stage, status='succeeded', producer_attempt=self.attempt.name,
                          recorded_at=utc(), inputs=inputs, evidence=evidence)
            put(path, dict(record, sha256=digest(record)))
        else:
            require(previous['evidence'] == evidence, f'{stage}: published evidence differs from stage receipt')
        checksum = file_hash(path)
        attempt_receipt(self.attempt, stage, 'succeeded', inputs=inputs, evidence=evidence,
                        stage_receipt_sha256=checksum, revalidated=previous is not None)
        return checksum


def workspace(folder, owner, partial_prefix):
    """Only reclaim this dispatcher's unpublished native tempdirs, under the writer lock."""
    require(not folder.is_symlink(), 'Invalid scratch directory')
    marker = folder / 'owner.json'
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        require(not marker.is_symlink() and json.loads(marker.read_bytes()) == owner, f'Unowned scratch: {folder}')
    else:
        put(marker, owner)
    for child in folder.iterdir():
        if re.fullmatch(re.escape(partial_prefix) + r'[a-z0-9_]{8}', child.name):
            require(child.is_dir() and not child.is_symlink(), 'Invalid private staging directory')
            shutil.rmtree(child)
    return folder


def work_output(ledger, stage, inputs):
    # Native publication and geometry caches share a private, recoverable workspace.
    return workspace(ledger / 'work' / stage, inputs, '.result-') / 'result'


def promote(candidate, destination):
    require(not candidate.is_symlink() and not os.path.lexists(destination), 'Refusing to overwrite publication')
    destination.parent.mkdir(parents=True, exist_ok=True)
    candidate.rename(destination)  # no copy/cross-device fallback
    fd = os.open(destination.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def audit_scratch(ledger, archive):
    roots = [ledger / 'work' / 'offline-audit', Path(tempfile.gettempdir()) / ('paph-audit-' + digest(str(ledger.resolve()))[:24])]
    owner = dict(project_ledger=str(ledger.resolve()), purpose='offline-extraction')
    for folder in roots:
        folder.parent.mkdir(parents=True, exist_ok=True)
        if folder.exists():
            workspace(folder, owner, 'paph-offline-')
    with ZipFile(archive) as z:
        needed = sum(i.file_size for i in z.infolist())
    place = max(roots, key=lambda folder: shutil.disk_usage(folder.parent).free)
    require(shutil.disk_usage(place.parent).free >= needed, f'Insufficient scratch for {needed} extracted bytes')
    return workspace(place, owner, 'paph-offline-')


def verify_published_bytes(root, manifest):
    """One sequential pass over the verified replay's entire transitive artifact set."""
    from paph.io import file_hash, member, read_json

    seen = {}
    def checked(base, rel, expected):
        path = member(base, rel)
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if identity not in seen:
            seen[identity] = file_hash(path)
        require(seen[identity] == expected, f'Published artifact SHA-256 mismatch: {path}')
        return path

    def artifacts(base, document):
        for entry in document['artifacts'].values():
            checked(base, entry['path'], entry['sha256'])

    artifacts(root, manifest)
    calibration = checked(root, 'calibration/manifest.json', manifest['calibration_manifest_hash'])
    artifacts(calibration.parent, read_json(calibration))
    for case, rel in manifest['case_manifests'].items():
        child = checked(root, rel, manifest['case_manifest_hashes'][case])
        artifacts(child.parent, read_json(child))


def checked_summary(root, manifest):
    from paph.io import file_hash, member, read_json

    scaling = manifest['profile'] == 'scaling'
    key = 'scaling' if scaling else 'summary'
    expected = {'scaling', 'scaling_samples'} if scaling else {'summary', 'statistics', 'policy_metrics', 'paired_figure'}
    entries = manifest['summary_artifacts']
    require(entries.keys() == expected, 'Missing registered summary artifacts')
    for k, entry in entries.items():
        require(entry == manifest['artifacts'][k] and file_hash(member(root, entry['path'])) == entry['sha256'],
                f'Published summary hash mismatch: {k}')
    if not scaling:
        summary = read_json(member(root, entries[key]['path']))
        require(summary['status'] == 'succeeded' and summary['profile'] == manifest['profile']
                and summary['benchmark_id'] == manifest['benchmark_id'], 'Summary publication mismatch')
    return entries


def check_calibration_cases(root, profile, manifest, selection, dataset):
    from paph.benchmark.calibrate import _choose, _configurations, parameter_trials
    from paph.io import fingerprint, member, read_json

    plan = manifest['profile']
    duration = plan['duration_s']
    observed = read_json(member(root, manifest['artifacts']['observations']['path']))
    for kind in ('prior', 'library'):
        if profile == 'research':
            prior = kind == 'prior'
            schedule = plan['validation' if prior else 'library']
            overrides = {'horizon_steps': max(plan['grid']['horizon_steps'])} if prior else {}
            window = [0, plan['score_from_s'] if prior else duration]
        else:
            schedule, overrides = plan['prior'], {'duration_s': 2 * duration}
            window = [0, duration] if kind == 'prior' else [duration, 2 * duration]
        configs = list(_configurations(plan, schedule, dataset, manifest, **overrides))
        for cfg, row in zip(configs, observed[kind], strict=True):
            data = cfg.model_dump(mode='json')
            data['constellation']['dataset_path'] = None
            require((row['scenario_id'], row['seed'], row['phase_s'], row['config_hash'], row['observed_s'], row['ticks']) ==
                    (cfg.scenario_id, cfg.seed, cfg.phase_s, fingerprint(data), window, round((window[1] - window[0]) / cfg.dt_sim)),
                    f'{profile}: calibration observations differ from registered {kind} cases')
        if profile == 'research' and kind == 'prior':
            trials = parameter_trials(plan['grid'])
            rows = read_json(member(root, manifest['artifacts']['validation_metrics']['path']))
            phases = {(c.scenario_id, c.seed): c.phase_s for c in configs}
            require(len(rows) == len(configs) * len(trials) and all(
                    r['scored_s'] == [plan['score_from_s'], duration] and r['phase_s'] == phases[r['scenario_id'], r['seed']]
                    for r in rows), 'Incomplete or misaligned validation metrics')
            policies, baseline, scores = _choose(rows, configs, trials)
            require(policies == selection['policies'] and baseline == selection['strongest_baseline'] and
                    scores == read_json(member(root, manifest['artifacts']['validation_scores']['path'])),
                    'Model selection differs from validation results')


def check_case(root, manifest, spec, selection):
    from paph.benchmark.runner import _configs
    from paph.io import file_hash, member, read_json
    from paph.simulation.artifacts import _config_data

    cid = spec.case_id
    rel = f'cases/{cid}/manifest.json'
    path = member(root, rel)
    require(manifest['case_manifests'][cid] == rel and file_hash(path) == manifest['case_manifest_hashes'][cid],
            f'{cid}: case manifest hash mismatch')
    child = read_json(path)
    require((child['kind'], child['case_id'], child['seed'], child['status'], child['policy_ids'], child['calibration_scope']) ==
            ('run', cid, spec.seed, 'succeeded', list(spec.policy_ids), 'benchmark') and
            child['policies'].keys() == set(spec.policy_ids) and all(v['status'] == 'succeeded' for v in child['policies'].values())
            and all(child[k] == manifest[k] for k in ('selection_hash', 'calibration_hash', 'calibration_manifest_hash')),
            f'{cid}: case or policy binding mismatch')
    dataset_rel = child['artifacts']['dataset_manifest']['path'] if manifest['profile'] == 'tle' else None
    if dataset_rel:
        require(child['artifacts']['dataset_manifest']['sha256'] == manifest['dataset_manifest_hash'], f'{cid}: wrong TLE input')
    cfg, policies = _configs(spec, selection, member(path.parent, dataset_rel) if dataset_rel else None, manifest)
    def config(key):
        entry = child['artifacts'][key]
        filename = member(path.parent, entry['path'])
        require(child[key] == entry['path'] and file_hash(filename) == entry['sha256'], f'{cid}: damaged {key}')
        return read_json(filename)
    require(config('config') == _config_data(cfg, dataset_rel) and
            (config('policy_configs') if 'policy_configs' in child else {}) ==
            {p: _config_data(c, dataset_rel) for p, c in policies.items() if c != cfg}, f'{cid}: registered config differs')
    return child


def rehearsal_evidence(store, studies, *, recheck):
    from paph.io import file_hash, member, read_json
    from paph.simulation.artifacts import verify

    record_path = member(store, 'ui/rehearsal.json')
    r = read_json(record_path)
    run_id = str(UUID(r['run_id']))
    root = store / 'runs' / run_id
    path = member(root, 'manifest.json')
    m = read_json(path)
    cfg = read_json(member(root, m['config']))
    expected = dict(kind='run', status='succeeded', verified=True, rerun=False, run_count=1, policy_count=3)
    require(r['schema_version'] == 1 and r['verified'] == expected and 0 < r['wall_s'] <= r['limit_s'] == 420 and
            len(r['steps']) == 5 and all(0 < step['elapsed_s'] <= r['wall_s'] for step in r['steps']) and
            r['fixture_run_id'] == read_json(member(store, 'ui/manifest.json'))['run_id'] and
            all(r[p + '_id'] == studies[p]['benchmark_id'] and
                r['steps'][3][p + '_summary_sha256'] == studies[p]['summary_artifacts']['summary']['sha256']
                for p in ('paper', 'ablation')) and
            (cfg['scenario_id'], cfg['seed'], cfg['duration_s'], cfg['horizon_steps'], cfg['candidate_limit'],
             cfg['planning']['budget_mode']) == ('gateway', 42, 60, 6, 4, 'interactive') and
            r['steps'][1]['run_id'] == run_id and r['steps'][1]['code_sha256'] == m['code_hash'] and
            m['status'] == 'succeeded' and m['run_id'] == run_id and m['terminal_count'] == 8 and
            set(m['policy_ids']) == set(r['policy_ids']) == {'strongest_signal', 'coordinated_nominal', 'risk_aware_mpc'} and
            m['code_hash'] == studies['paper']['code_hash'] and m['artifacts']['config']['sha256'] == r['config_sha256'] and
            m['calibration_manifest_hash'] == file_hash(member(store, 'calibration/demo/manifest.json')),
            'Rehearsal does not match the live run, fixture or studied benchmarks')
    if recheck:
        require(verify(root) == expected, 'Recorded rehearsal did not pass replay verification')
    return dict(run_id=run_id, rehearsal_sha256=file_hash(record_path), run_manifest_sha256=file_hash(path), replay=expected)


def delivery_sources(project, *, materials, inventory=None):
    from paph.io import file_hash
    from paph.materials.archive import _sources, _references
    from paph.materials.build import _skill

    entries = _sources(project)
    if materials:
        from itertools import chain
        entries = chain(entries, _references(project, _skill(project)))
    else:
        entries = (e for e in entries if e.name.startswith(('frontend/', 'src/paph/api/'))
                   or e.name in {'package-lock.json', 'package.json', '.node-version', 'src/paph/cli.py', 'scripts/cloud_job/deliver.sh'})
    return digest({e.name: file_hash(e.path) if inventory is None else inventory[e.name] for e in entries})


def material_extras(store, *, recheck):
    """The other archive inputs, outside the four already verified research studies."""
    from paph.io import file_hash, member, read_json
    from paph.simulation.artifacts import verify

    ui = read_json(member(store, 'ui/manifest.json'))
    runs = {ui['run_id'], *(v['run_id'] for v in ui['viewports']),
            *(v['run_id'] for v in ui['images'].values() if 'run_id' in v)}
    roots = ['benchmarks/smoke', 'runs/quickstart', 'runs/tle-offline-check', *(f'runs/{str(UUID(r))}' for r in sorted(runs))]
    hashes = {}
    for rel in roots:
        path = member(store, rel + '/manifest.json')
        if recheck:
            require(verify(path.parent)['status'] == 'succeeded', f'{rel}: incomplete material input')
        hashes[rel] = file_hash(path)
    for entry in ui['images'].values():
        require(file_hash(member(store / 'ui', entry['path'])) == entry['sha256'], 'Damaged screenshot')
    return hashes


def materials_evidence(root, studies, inputs, *, recheck):
    from paph.io import file_hash, member, read_json
    from paph.materials.archive import _generated
    from scripts.verify_offline import _checksums

    root = root.resolve(strict=True)
    sums = member(root, 'SHA256SUMS').read_text()
    checks = _checksums(sums)
    require(delivery_sources(Path.cwd(), materials=True, inventory=checks) == inputs['source_hash'],
            'Packaged sources differ from the materials dispatch')
    for rel, expected in {**inputs['other_publications'], **{f'benchmarks/{p}': s['manifest_sha256'] for p, s in studies.items()}}.items():
        require(checks[f'artifacts/{rel}/manifest.json'] == expected, f'Packaged manifest mismatch: {rel}')
    rehearsal = inputs['rehearsal_evidence']
    require(checks['artifacts/ui/rehearsal.json'] == rehearsal['rehearsal_sha256'] and
            checks[f'artifacts/runs/{rehearsal["run_id"]}/manifest.json'] == rehearsal['run_manifest_sha256'],
            'Packaged rehearsal differs from its verified publication')
    archive = member(root, 'submission.zip')
    sidecar = _checksums(member(root, 'submission.zip.sha256').read_text())
    require(sidecar.keys() == {'submission.zip'}, 'Invalid archive checksum sidecar')
    archive_sha = sidecar['submission.zip']
    # A new package's writer just streamed and hashed the ZIP. An old ZIP must be rehashed.
    if recheck:
        require(file_hash(archive) == archive_sha, 'Published archive hash mismatch')
    with ZipFile(archive) as z:
        require(z.read('SHA256SUMS') == sums.encode(), 'Published material inventory differs from ZIP')
    for e in _generated(root):
        require(checks[e.name] == file_hash(e.path), f'Damaged material: {e.name}')
    for name in ('OFFLINE.md', 'INPUT_REFERENCES.json'):
        require(file_hash(member(root, name)) == checks[name], f'Damaged material: {name}')
    profiles = read_json(member(root, 'defense-evidence.json'))['profiles']
    require(profiles.keys() == studies.keys() and all(profiles[p]['manifest_sha256'] == s['manifest_sha256'] and
            profiles[p]['manifest']['benchmark_id'] == s['benchmark_id'] for p, s in studies.items()),
            'Published materials not bound to verified studies')
    return dict(archive_sha256=archive_sha, inventory_sha256=file_hash(root / 'SHA256SUMS'),
                evidence_sha256=checks['defense-evidence.json'])


def audit_evidence(store, archive_sha, studies, rehearsal):
    from paph.io import file_hash, member, read_json

    path = member(store, 'submission/offline-audit.json')
    r = read_json(path)
    paper = studies['paper']
    require(r['schema_version'] == 1 and r['archive_sha256'] == archive_sha and r['benchmark_id'] == paper['benchmark_id'] and
            r['run_id'] == rehearsal['run_id'] and r['verified'] == rehearsal['replay'] and
            r['paired_figure_sha256'] == paper['summary_artifacts']['paired_figure']['sha256'] and
            r['provenance'] == dict(code_hash=paper['code_hash'], dependency_hash=paper['dependency_hash'],
                                    benchmark_ids={p: v['benchmark_id'] for p, v in studies.items()}) and
            r['expanded_members_hashed'] > 0 and r['input_alias_count'] >= 0,
            'Offline audit does not bind the verified archive, benchmarks, replay and redrawn figure')
    return dict(audit_sha256=file_hash(path), archive_sha256=archive_sha, paired_figure_sha256=r['paired_figure_sha256'],
                run_id=r['run_id'], verified=r['verified'])
