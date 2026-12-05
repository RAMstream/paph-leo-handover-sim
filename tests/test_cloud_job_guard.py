"""Allocation preflight and read-only supervisor recovery on Linux."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


if sys.platform != 'linux':
    pytest.skip('Linux cloud supervisor', allow_module_level=True)

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
spec = importlib.util.spec_from_file_location('cloud_status', SCRIPTS / 'cloud_job/status.py')
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(value) + '\n')


def allocation(tmp_path, monkeypatch, version, quota, gib, affinity=32):
    # proc reports membership relative to the namespace on v2 and relative to
    # the hierarchy on v1. Limits are on the parent; the leaf is unlimited.
    proc = tmp_path / 'proc'
    mounts = []
    pid = os.getpid()
    if version == 2:
        entries = '0::/worker'
        configs = [('cgroup2', 'rw', {'cpu.max': (f'{quota} 100000', 'max 100000'),
                    'memory.max': (gib * 2**30, 'max')})]
    else:
        entries = '3:cpu,cpuacct:/tenant/worker\n4:memory:/tenant/worker'
        configs = [('cgroup', 'rw,cpu,cpuacct', {'cpu.cfs_quota_us': (quota, -1),
                    'cpu.cfs_period_us': (100000, 100000)}),
                   ('cgroup', 'rw,memory', {'memory.limit_in_bytes': (gib * 2**30, 2**63 - 4096),
                    'memory.usage_in_bytes': (1024, 1024)})]
    for index, (fs, options, counters) in enumerate(configs):
        root = tmp_path / f'controller-{index}'
        mounts.append(f'{index + 5} 1 0:1 /tenant {root} rw - {fs} none {options}')
        put(root / 'worker/cgroup.procs', pid)
        for name, (parent, child) in counters.items():
            put(root / name, parent)
            put(root / 'worker' / name, child)
    put(proc / 'self/mountinfo', '\n'.join(mounts))
    put(proc / str(pid) / 'cgroup', entries)
    put(proc / 'meminfo', f'MemTotal: {128 * 2**20} kB')
    monkeypatch.setattr(status, 'PROC', proc)
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: set(range(affinity)))


@pytest.mark.parametrize('version', [1, 2])
def test_downgraded_allocation_rejects_requested_workers_and_memory(tmp_path, monkeypatch, version):
    allocation(tmp_path, monkeypatch, version, 50000, 2)
    with pytest.raises(ValueError) as exc:
        status.require_capacity(32, '60')
    message = str(exc.value)
    assert 'requested 32 jobs, effective 0.5 cores' in message and 'quota 0.5' in message
    assert 'requested 60 GiB, effective 2 GiB' in message


@pytest.mark.parametrize('version', [1, 2])
def test_original_allocation_accepts_requested_floor(tmp_path, monkeypatch, version):
    allocation(tmp_path, monkeypatch, version, 3200000, 60)
    assert status.require_capacity(32, '60')['effective_memory_bytes'] == 60 * 2**30
    with pytest.raises(ValueError, match='insufficient memory'):
        status.require_capacity(1, '61')


@pytest.mark.parametrize(('quota', 'gib'), [(50000, 2), (3200000, 60)])
def test_hybrid_container_can_hide_unused_unified_mount(tmp_path, monkeypatch, quota, gib):
    allocation(tmp_path, monkeypatch, 1, quota, gib)
    membership = tmp_path / 'proc' / str(os.getpid()) / 'cgroup'
    put(membership, membership.read_text() + '0::/tenant/worker')
    if gib == 2:
        with pytest.raises(ValueError, match=r'requested 32 jobs, effective 0\.5.*effective 2 GiB'):
            status.require_capacity(32, '60')
    else:
        assert status.require_capacity(32, '60')['effective_cpus'] == 32

    # Memory is not attached to v1: an invisible v2 limit cannot be ruled out.
    put(membership, '3:cpu,cpuacct:/tenant/worker\n0::/tenant/worker')
    with pytest.raises(ValueError, match='Cannot resolve cgroup mounts'):
        status.require_capacity(1, None)


def test_affinity_limits_jobs_but_no_implied_memory_floor(tmp_path, monkeypatch):
    allocation(tmp_path, monkeypatch, 2, 3200000, 1, affinity=1)
    with pytest.raises(ValueError, match='requested 2 jobs, effective 1 cores'):
        status.require_capacity(2, None)
    assert status.require_capacity(1, None)['effective_cpus'] == 1


def test_runner_fails_before_scientific_import_or_dispatch(tmp_path):
    # Exercise the actual supervisor in an isolated project. The sentinel keeps
    # this test incapable of starting a study even if the guard regresses.
    (tmp_path / 'scripts').symlink_to(SCRIPTS, target_is_directory=True)
    imported = tmp_path / 'imported'
    put(tmp_path / 'src/paph/__init__.py', f"from pathlib import Path\nPath({str(imported)!r}).touch()\nraise RuntimeError('unexpected scientific import')")
    run = tmp_path / 'attempt'
    jobs = len(os.sched_getaffinity(0)) + 1
    env = {k: v for k, v in os.environ.items() if not k.startswith('PAPH_')}
    env.update(PAPH_RUN_DIR=str(run), PAPH_PYTHON=sys.executable, PAPH_JOBS_CALIBRATION='1', PAPH_JOBS_CASES=str(jobs))
    result = subprocess.run(['bash', 'scripts/cloud_job/run.sh'], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=10)
    state = json.loads((run / 'state.json').read_text())
    assert result.returncode != 0 and state['stage'] == 'preflight' and state['status'] == 'failed'
    assert f'insufficient CPU: requested {jobs} jobs' in state['error']
    assert not imported.exists() and not (run / 'observer.json').exists()
    assert json.loads((run / 'checkpoints/preflight.receipt.json').read_bytes())['status'] == 'failed'
    report = status.snapshot(run)
    assert report['checkpoint_stages'] == []
    assert 'stage_checkpoints=0/' in status.display(report)


def assert_interrupted(run, state, reason):
    path = run / 'state.json'
    put(path, json.dumps(state))
    stored = path.read_bytes()
    report = status.snapshot(run)
    assert report['observed_status'] == 'interrupted' and report['state']['status'] == 'running'
    assert report['resources']['runner_alive'] is False and reason in report['resources']['reason']
    text = status.display(report)
    assert 'observed=interrupted' in text and 'stored=running' in text
    assert path.read_bytes() == stored


def test_missing_legacy_supervisor_is_interrupted(tmp_path, monkeypatch):
    monkeypatch.setattr(status, 'PROC', tmp_path / 'proc')
    assert_interrupted(tmp_path, dict(status='running', pid=9), 'PID missing')


@pytest.mark.parametrize('field', ['boot_id', 'pid1_start_ticks', 'supervisor_start_ticks'])
def test_replaced_supervisor_is_not_sampled_as_live(tmp_path, field):
    pid = os.getpid()
    identity = status.supervisor_identity(pid)
    identity[field] = 'another-boot' if field == 'boot_id' else identity[field] + 1
    assert_interrupted(tmp_path, dict(status='running', pid=pid, supervisor_identity=identity), 'identity changed')


def test_recycled_legacy_pid_with_released_lock_is_interrupted(tmp_path):
    (tmp_path / '.state.lock').touch()
    assert_interrupted(tmp_path, dict(status='running', pid=os.getpid(), started_at=status.iso()), 'state lock')


def test_matching_live_supervisor_remains_running(tmp_path):
    pid = os.getpid()
    put(tmp_path / 'state.json', json.dumps(dict(status='running', pid=pid, supervisor_identity=status.supervisor_identity(pid))))
    report = status.snapshot(tmp_path)
    assert report['observed_status'] == 'running' and pid in report['resources']['pids']


def test_interruption_never_counts_uncommitted_stage_as_a_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(status, 'PROC', tmp_path / 'no-proc')
    order = ['preflight', 'calibrate-research', 'benchmark-paper']
    put(tmp_path / 'state.json', json.dumps(dict(status='running', stage=order[1], pid=123,
        stage_order=order, completed_stages=order[:2])))
    folder = tmp_path / 'checkpoints'
    put(folder / 'preflight.receipt.json', json.dumps({'stage': 'preflight', 'status': 'succeeded'}))
    put(folder / '.calibrate-research.pending', 'incomplete')
    put(folder / 'unregistered.receipt.json', json.dumps({'stage': 'unregistered', 'status': 'succeeded'}))
    report = status.snapshot(tmp_path)
    assert report['observed_status'] == 'interrupted'
    assert report['checkpoint_stages'] == ['preflight']
    assert 'stage_checkpoints=1/3  latest=preflight' in status.display(report)
