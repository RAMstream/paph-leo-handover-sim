#!/usr/bin/env bash
# Run from the project root. A restart uses a fresh PAPH_RUN_DIR and --resume;
# published numerical outputs are never overwritten or accepted on existence alone.
set -eu
export PAPH_PYTHON=${PAPH_PYTHON:-"$PWD/.venv/bin/python"}
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 BLIS_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 OMP_DYNAMIC=FALSE MKL_DYNAMIC=FALSE
export PYTHONUNBUFFERED=1 PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"
# Preserve a failed state for a misconfigured interpreter, too.
interpreter=$PAPH_PYTHON
if [[ $interpreter != /* || ! -x $interpreter ]]; then interpreter=python3; fi
exec "$interpreter" - "$@" <<'PY'
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import tomllib

from scripts.cloud_job.status import require_capacity, supervisor_identity
from scripts.cloud_job.stages import (StageLedger, attempt_receipt, audit_evidence, check_calibration_cases, check_case, checked_summary,
                                     delivery_sources, material_extras, materials_evidence, put, rehearsal_evidence,
                                     promote, require, utc, verify_published_bytes, work_output)


def lock(path):
    fd = path.open('a')  # never unlink a lock inode, including on failure
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fd.close()
        raise RuntimeError(f'Another writer holds {path}') from None
    return fd


run = Path(os.environ.get('PAPH_RUN_DIR', ''))
require(run.is_absolute(), 'Set PAPH_RUN_DIR to a fresh absolute run-state directory')
run.mkdir(parents=True, exist_ok=True)
run_lock = lock(run / '.state.lock')
require(not (run / 'state.json').exists(), 'Use a fresh PAPH_RUN_DIR (also for --resume); prior attempt retained')
store = Path('artifacts')
ledger = store / '.cloud-job'
tle_id = '473dec57b9b3b020'
outputs = [('calibrate', 'research'), ('benchmark', 'paper'), ('benchmark', 'ablation'),
           ('calibrate', 'tle'), ('benchmark', 'tle'), ('benchmark', 'scaling')]
order = [f'{op}-{p}' for kind, p in outputs for op in ((kind,) if kind == 'calibrate' else (kind, 'summarize', 'replay'))]
delivery = ('rehearsal', 'materials', 'offline-audit') if os.environ.get('PAPH_DELIVERY', '0') == '1' else ()
now = utc()
state = dict(schema_version=1, status='running', stage='preflight', started_at=now, stage_started_at=now,
             pid=os.getpid(), supervisor_identity=supervisor_identity(os.getpid()),
             stage_order=['preflight', *order, *delivery], completed_stages=[])
put(run / 'state.json', state)


class Stopped(BaseException):
    def __init__(self, sig):
        self.sig = sig


# Delay raising during Popen until we have the process-group ID for cleanup.
launching = False
pending_signal = None


def interrupt(sig, frame):
    global pending_signal
    pending_signal = sig
    if not launching:
        raise Stopped(sig)


def enter(stage, jobs):
    state.update(stage=stage, stage_started_at=utc(), jobs=jobs, log=f'{stage}.log')
    os.environ.update(PAPH_STAGE=stage, PAPH_JOBS=str(jobs))
    put(run / 'state.json', state)
    print(state['stage_started_at'], stage, flush=True)


def stop_group(proc):
    # All spawn-pool workers inherit the observer's process group. Do not just
    # terminate its coordinator and leave CPU workers running after ownership ends.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            proc.poll()
            os.killpg(proc.pid, 0)
            time.sleep(0.1)
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def execute(argv, *, receipt=False):
    global launching
    log = run / state['log']
    with log.open('ab', buffering=0) as out:
        proc = None
        try:
            launching = True
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if receipt else out,
                                    stderr=out, start_new_session=True, pass_fds=(project_lock.fileno(),))
            launching = False
            if pending_signal is not None:
                raise Stopped(pending_signal)
            data, _ = proc.communicate()
            if data:
                out.write(data)
            if proc.returncode:
                raise subprocess.CalledProcessError(proc.returncode, argv)
            if receipt:
                return json.loads(data)
        except BaseException:
            if proc is not None:
                stop_group(proc)
            raise
        finally:
            launching = False


def cli(*args, receipt=False, cpu=None):
    argv = [os.environ['PAPH_PYTHON'], 'scripts/cloud_job/observe.py', *args]
    if cpu is not None:
        argv = ['taskset', '--cpu-list', str(cpu), *argv]
    return execute(argv, receipt=receipt)


def check_lock():
    # Validate the active platform branch, not merely membership in the union
    # of versions allowed on Windows, Linux and different Python versions.
    from importlib.metadata import version
    from packaging.markers import Marker
    packages = {p['name']: p for p in tomllib.loads(Path('uv.lock').read_text())['package']
                if any(Marker(m).evaluate() for m in p.get('resolution-markers', [])) or not p.get('resolution-markers')}
    root = 'paph-leo-handover-sim'
    todo = [root, *(dep['name'] for dep in packages[root]['optional-dependencies']['tle'])]
    seen = set()
    while todo:
        name = todo.pop()
        if name not in seen:
            p = packages[name]
            require(version(name) == p['version'], f'Installed {name} differs from active uv.lock branch')
            seen.add(name)
            todo.extend(dep['name'] for dep in p.get('dependencies', [])
                        if 'marker' not in dep or Marker(dep['marker']).evaluate())


def current(record):
    for k, expected in hashes.items():
        require(record.get(k) == expected, f'{state["stage"]}: {k} differs from current runtime')
    require(record.get('environment', {}).get('threads') == runtime['environment']['threads'],
            'Artifact did not use registered single-thread settings')
    require(all(record['environment'].get(k) == runtime['environment'][k] for k in ('python', 'implementation')),
            'Artifact interpreter differs from registered runtime')


def check_output(kind, profile, root, calibration):
    m = read_json(member(root, 'manifest.json'))
    current(m)
    did = tle_id if profile == 'tle' else 'synthetic'
    require(m['schema_version'] == 2 and m['status'] == 'succeeded' and m['dataset_id'] == did,
            f'Not a completed current {kind}/{profile} publication')
    if profile == 'tle':
        require(m['dataset_manifest_hash'] == dataset_sha, 'TLE manifest changed')
    if kind == 'calibrate':
        plan = design['calibration'][profile]
        m, s = checked_bundle(root, purpose=profile, dataset_id=did, dataset_hash=dataset_sha if profile == 'tle' else None)
        require(m['profile'] == plan and m['profile_hash'] == fingerprint(plan) and m['block_count'] > 0,
                'Calibration profile or innovation blocks mismatch')
        require(s['provenance']['profile_hash'] == m['profile_hash'] and s['provenance']['code_hash'] == m['code_hash']
                and 'observations' in m['artifacts'], 'Missing calibration evidence')
        if profile == 'tle':
            source = read_json(research / 'selection.json')
            require(s['provenance']['source_selection_hash'] == file_hash(research / 'selection.json') and
                    all(s[k] == source[k] for k in ('policies', 'strongest_baseline')), 'TLE research selection mismatch')
        else:
            require({'validation_metrics', 'validation_scores', 'validation_predictor', 'validation_blocks'} <= m['artifacts'].keys()
                    and s['provenance']['validation_metrics_hash'] == m['artifacts']['validation_metrics']['sha256'],
                    'Incomplete research validation evidence')
        dataset = (Path('data/tle') / tle_id / 'manifest.json').resolve() if profile == 'tle' else None
        check_calibration_cases(root, profile, m, s, dataset)
        return dict(manifest_sha256=file_hash(root / 'manifest.json'), dataset_id=did, profile_hash=m['profile_hash'],
                    selection_hash=m['selection_hash'], calibration_hash=m['calibration_hash'], block_count=m['block_count'])
    plan = design['benchmarks'][profile]
    specs = case_specs(profile)
    require(m['kind'] == 'benchmark' and m['profile'] == profile and m['profile_config'] == plan
            and m['profile_hash'] == fingerprint(plan) and m['calibration_manifest_hash'] == file_hash(calibration / 'manifest.json'),
            'Benchmark profile/calibration binding mismatch')
    require(m['expected_case_ids'] == [s.case_id for s in specs] and m['case_design'] == {s.case_id: s.design() for s in specs}
            and set(m['case_manifest_hashes']) == set(m['case_manifests']) == set(m['expected_case_ids']),
            'Study case registry mismatch')
    entries = checked_summary(root, m)
    selection = read_json(calibration / 'selection.json')
    require(m['selection_hash'] == file_hash(calibration / 'selection.json') and
            m['calibration_hash'] == file_hash(calibration / 'predictor.json') and
            m['strongest_baseline'] == selection['strongest_baseline'], 'Selection binding mismatch')
    for s in specs:
        current(check_case(root, m, s, selection))
    if profile == 'scaling':
        from paph.materials.evidence import _check_scaling
        paths = {k: member(root, v['path']) for k, v in entries.items()}
        _check_scaling(m, read_json(paths['scaling']), paths, selection)
    return dict(manifest_sha256=file_hash(root / 'manifest.json'), benchmark_id=m['benchmark_id'],
                profile_hash=m['profile_hash'], code_hash=m['code_hash'], dependency_hash=m['dependency_hash'],
                case_count=len(specs), policy_count=sum(len(s.policy_ids) for s in specs), summary_artifacts=entries)


def completed(stage, inputs, evidence, prior):
    require(state['stage'] == stage, 'Stage ownership changed')
    current(provenance())
    require(file_hash(Path('uv.lock')) == inputs['lock_sha256'], 'uv.lock changed during stage')
    checkpoint = checkpoints.finish(stage, inputs, evidence, prior)
    state['completed_stages'].append(stage)
    put(run / 'state.json', state)
    return checkpoint


def work():
    global project_lock, hashes, runtime, dataset_sha, design, research, checkpoints, provenance
    global file_hash, fingerprint, member, read_json, checked_bundle, case_specs
    require(sys.argv[1:] in ([], ['--resume']), 'Usage: bash scripts/cloud_job/run.sh [--resume]')
    resume = bool(sys.argv[1:])
    ledger.mkdir(parents=True, exist_ok=True)
    project_lock = lock(ledger / 'writer.lock')
    py = Path(os.environ['PAPH_PYTHON'])
    require(py.is_absolute() and py.is_file() and os.access(py, os.X_OK), 'PAPH_PYTHON must be an absolute callable Python')
    require(Path('scripts/cloud_job/observe.py').is_file(), 'Run from the project root with the observer installed')
    require(os.environ.get('PAPH_DELIVERY', '0') in ('0', '1'), 'PAPH_DELIVERY must be 0 or 1')
    if delivery:
        require(Path('scripts/cloud_job/deliver.sh').is_file(), 'Requested delivery script is missing')
    jobs = os.environ.get('PAPH_JOBS', '1')
    cal_jobs = int(os.environ.get('PAPH_JOBS_CALIBRATION', jobs))
    case_jobs = int(os.environ.get('PAPH_JOBS_CASES', jobs))
    require(min(cal_jobs, case_jobs) >= 1, 'Worker counts must be positive')
    state['resources'] = require_capacity(max(cal_jobs, case_jobs), os.environ.get('PAPH_MIN_MEMORY_GIB'))
    from paph.benchmark.calibrate import checked_bundle, dataset_input, study_design
    from paph.benchmark.runner import case_specs
    from paph.io import file_hash, fingerprint, member, read_json
    from paph.simulation.artifacts import provenance
    check_lock()
    lock_sha = file_hash(Path('uv.lock'))
    runtime = provenance()
    hashes = {k: runtime[k] for k in ('code_hash', 'dependency_hash')}
    pins = {**hashes, 'lock_sha256': lock_sha}
    for k, v in pins.items():
        require(os.environ.get('PAPH_EXPECTED_' + k.upper(), v) == v, f'Deployment fingerprint mismatch: {k}')
    _, dataset = dataset_input('tle', Path('data/tle') / tle_id / 'manifest.json')
    require(dataset['dataset_id'] == tle_id, 'Frozen TLE ID mismatch')
    dataset_sha = dataset['dataset_manifest_hash']
    state.update(**pins, dataset_id=tle_id, dataset_manifest_hash=dataset_sha, resume=resume)
    design = study_design()
    threads = {k: os.environ[k] for k in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
                                          'BLIS_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS',
                                          'OMP_DYNAMIC', 'MKL_DYNAMIC')}
    pins.update(threads=threads, python=runtime['environment']['python'])
    checkpoints = StageLedger(ledger, run, resume)
    attempt_receipt(run, 'preflight', 'succeeded', inputs=pins, resources=state['resources'],
                    affinity=sorted(os.sched_getaffinity(0)), supervisor_identity=state['supervisor_identity'],
                    calibration_jobs=cal_jobs, case_jobs=case_jobs, dataset_id=tle_id,
                    dataset_manifest_hash=dataset_sha, design_sha256=fingerprint(design))
    state['completed_stages'].append('preflight')
    studies = {}
    research = store / 'calibration/research'
    for kind, profile in outputs:
        jobs = cal_jobs if kind == 'calibrate' else case_jobs
        if profile == 'scaling':
            jobs = 1  # all preceding CLI processes, including their pools, have exited
        stage = f'{kind}-{profile}'
        enter(stage, jobs)
        root = store / ('calibration' if kind == 'calibrate' else 'benchmarks') / profile
        calibration = store / 'calibration' / ('tle' if profile == 'tle' else 'research')
        inputs = dict(pins, output=str(root), profile_hash=fingerprint(design['calibration' if kind == 'calibrate' else 'benchmarks'][profile]),
                      settings_hash=fingerprint(design['settings']))
        args = [kind, '--profile', profile, '--output', str(root)]
        if kind == 'benchmark':
            args.extend(['--calibration', str(calibration)])
            inputs['calibration_manifest_hash'] = file_hash(calibration / 'manifest.json')
            if profile != 'scaling':
                args.extend(['--checkpoint-dir', str((ledger / 'cases' / lock_sha / profile).resolve())])
        elif profile == 'research':
            args.extend(['--checkpoint-dir', str((ledger / 'validation' / lock_sha).resolve())])
        elif profile == 'tle':
            selection = research / 'selection.json'
            args.extend(['--selection', str(selection)])
            inputs['source_selection_hash'] = file_hash(selection)
        if profile == 'tle':
            args.extend(['--dataset', tle_id])
            inputs['dataset_manifest_hash'] = dataset_sha
        require(file_hash(Path('uv.lock')) == lock_sha, 'uv.lock changed during the job')
        reused = os.path.lexists(root)
        if not reused and '--checkpoint-dir' in args:
            progress = Path(args[args.index('--checkpoint-dir') + 1])
            require(not progress.exists() or (resume and (ledger / f'{stage}.json').is_file()),
                    f'{stage}: cannot inherit unbound partial results')
        prior = checkpoints.begin(stage, inputs, published=reused)
        require(not root.is_symlink(), f'{stage}: publication root cannot be a symlink')
        candidate = root if reused else work_output(ledger, stage, inputs)
        recovered = not reused and os.path.lexists(candidate)
        require(not candidate.is_symlink(), f'{stage}: invalid private publication')
        args[args.index('--output') + 1] = str(candidate)
        cpu = None
        if profile == 'scaling':
            dispatch = ledger / 'scaling-dispatch.json'
            if not reused and not recovered:
                cpu = max(os.sched_getaffinity(0))
                put(dispatch, dict(producer_attempt=run.name, cpu=cpu, jobs=1, threads=threads, inputs=inputs))
            launch = read_json(dispatch)
            require(launch['inputs'] == inputs and launch['jobs'] == 1 and launch['threads'] == threads and
                    type(launch['cpu']) is int, 'Unbound scaling dispatch')
        if reused or recovered:
            (run / state['log']).write_text(f'Explicit resume: checking {candidate}\n')
        else:
            cli(*args, cpu=cpu)
        publication = check_output(kind, profile, candidate, calibration)
        if (reused or recovered) and kind == 'benchmark':
            verify_published_bytes(candidate, read_json(candidate / 'manifest.json'))
        if not reused:
            promote(candidate, root)
        if profile == 'scaling':
            publication['dispatch'] = launch
        published = completed(stage, inputs, publication, prior)
        verified = None
        if kind == 'benchmark':
            summary_stage = f'summarize-{profile}'
            enter(summary_stage, 1)
            summary_inputs = dict(pins, publication=published)
            prior = checkpoints.begin(summary_stage, summary_inputs)
            if prior is None:
                cli('benchmark', 'summarize', str(root))
            # Generation already published a summary. The explicit summary command must
            # agree, not silently repair or replace a previously checkpointed publication.
            manifest_sha = file_hash(root / 'manifest.json')
            require(manifest_sha == publication['manifest_sha256'], 'Summarization changed the registered publication')
            manifest = read_json(root / 'manifest.json')
            entries = checked_summary(root, manifest) if prior is None else publication['summary_artifacts']
            summary = completed(summary_stage, summary_inputs, dict(manifest_sha256=manifest_sha,
                                benchmark_id=manifest['benchmark_id'], summary_artifacts=entries), prior)
            replay_stage = f'replay-{profile}'
            enter(replay_stage, 1)
            replay_inputs = dict(pins, summary=summary, manifest_sha256=manifest_sha)
            prior = checkpoints.begin(replay_stage, replay_inputs)
            if prior is None:
                verified = cli('replay', str(root), '--verify', receipt=True)
            else:
                # This attempt already rehashed every published byte before admitting
                # the benchmark. The bound native replay need not decompress them again.
                require(reused, 'Replay receipt without its published benchmark')
                verified = prior['evidence']['replay']
            require(verified == dict(kind='benchmark', status='succeeded', verified=True, rerun=False,
                    run_count=publication['case_count'], policy_count=publication['policy_count']), 'Unexpected replay result')
            completed(replay_stage, replay_inputs, dict(benchmark_id=manifest['benchmark_id'],
                      manifest_sha256=manifest_sha, replay=verified), prior)
            studies[profile] = publication
        put(run / f'{stage}.receipt.json', dict(inputs, reused=(reused or recovered), verified_at=utc(), replay=verified,
                                               manifest_sha256=publication['manifest_sha256']))
    for stage in delivery:
        enter(stage, 1)
        target = {'rehearsal': 'ui/rehearsal.json', 'materials': 'submission', 'offline-audit': 'submission/offline-audit.json'}[stage]
        reused = os.path.lexists(store / target)
        inputs = dict(pins, output=str(store / target))
        if stage == 'rehearsal':
            ui = read_json(member(store, 'ui/manifest.json'))
            from uuid import UUID
            fixture = store / 'runs' / str(UUID(ui['run_id']))
            from paph.simulation.artifacts import verify
            if reused:
                require(verify(fixture)['status'] == 'succeeded', 'Invalid saved rehearsal fixture')
            checked_bundle(store / 'calibration/demo', purpose='demo', dataset_id='synthetic')
            fixture_cal = Path('src/paph/resources/fixtures/calibration')
            checked_bundle(fixture_cal, purpose='smoke', dataset_id='fixture')
            inputs.update(source_hash=delivery_sources(Path.cwd(), materials=False),
                          studies={p: studies[p]['manifest_sha256'] for p in ('paper', 'ablation')},
                          ui_manifest=file_hash(member(store, 'ui/manifest.json')), fixture_manifest=file_hash(member(fixture, 'manifest.json')),
                          fixture_calibration_manifest=file_hash(member(fixture_cal, 'manifest.json')),
                          demo_manifest=file_hash(member(store, 'calibration/demo/manifest.json')))
        elif stage == 'materials':
            inputs.update(source_hash=delivery_sources(Path.cwd(), materials=True), rehearsal=rehearsal_ckpt,
                          rehearsal_evidence=rehearsal,
                          studies={p: s['manifest_sha256'] for p, s in studies.items()},
                          other_publications=material_extras(store, recheck=reused))
        else:
            inputs.update(materials=materials_ckpt, archive_sha256=materials['archive_sha256'],
                          verifier_sha256=file_hash(Path('scripts/verify_offline.py')))
            os.environ['PAPH_ARCHIVE_SHA256'] = materials['archive_sha256']
        prior = checkpoints.begin(stage, inputs, published=reused)
        require(not (store / target).is_symlink(), f'{stage}: publication cannot be a symlink')
        candidate = store / target
        recovered = False
        if stage == 'materials' and not reused:
            candidate = work_output(ledger, stage, inputs)
            recovered = os.path.lexists(candidate)
            os.environ['PAPH_MATERIALS_OUTPUT'] = str(candidate.resolve())
        if not (reused or recovered) or (stage == 'offline-audit' and prior is None):
            execute(['bash', 'scripts/cloud_job/deliver.sh', stage])
        if stage == 'rehearsal':
            rehearsal = rehearsal_evidence(store, studies, recheck=reused)
            rehearsal_ckpt = completed(stage, inputs, rehearsal, prior)
        elif stage == 'materials':
            materials = materials_evidence(candidate, studies, inputs, recheck=(reused or recovered))
            if not reused:
                promote(candidate, store / target)
            materials_ckpt = completed(stage, inputs, materials, prior)
        else:
            completed(stage, inputs, audit_evidence(store, materials['archive_sha256'], studies, rehearsal), prior)


code = 1
try:
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupt)
    work()
    code = 0
except Stopped as exc:
    code = 128 + exc.sig
    state['error'] = f'Interrupted by {signal.Signals(exc.sig).name}'
except Exception as exc:
    if isinstance(exc, subprocess.CalledProcessError):
        code = exc.returncode if exc.returncode > 0 else 128 - exc.returncode
    state['error'] = f'{type(exc).__name__}: {exc}'
finally:
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)
    if code and not (run / 'checkpoints' / (state['stage'] + '.receipt.json')).exists():
        attempt_receipt(run, state['stage'], 'failed', error=state.get('error'), exit_code=code)
    state.update(status='succeeded' if code == 0 else 'failed', ended_at=utc(), exit_code=code)
    put(run / 'state.json', state)
    print(state['ended_at'], state['status'], state['stage'], state.get('error', ''), flush=True)
sys.exit(code)
PY
