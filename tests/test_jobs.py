"""Lifecycle hooks are test-only. A worker takes run_worker's keyword arguments, can gate
before/after calling it, and may raise. The application exposes no hook in its request schema.
All success manifests in these tests are produced by the common simulation orchestrator.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import multiprocessing as mp
import os
from pathlib import Path
import select
import threading
from time import monotonic

import pytest

from paph.api.jobs import JobRunner, run_worker

CTX = mp.get_context('spawn')
POLICY = 'strongest_signal'
TIMEOUT = 20


def submit(runner, seed=42):
    from paph.config import scenario_config
    cfg = scenario_config('tiny', terminal_count=2, overrides={
        'duration_s': 10.0, 'seed': seed, 'horizon_steps': 2, 'candidate_limit': 2,
        'planning': {'budget_mode': 'interactive'},
    })
    request = dict(scenario_id='tiny', orbit_dataset_id=cfg.orbit_dataset_id, duration_s=cfg.duration_s,
                   terminal_count=2, policy_ids=[POLICY], seed=seed, horizon_steps=2, candidate_limit=2)
    return runner.submit(request, cfg.model_dump(mode='json'), None)['run_id']


@contextmanager
def running(runner):
    runner.start()
    try:
        yield runner
    finally:
        runner.close()


def finished(runner, id):
    # Wait for committed DB transitions, not an estimated simulation or startup duration.
    with runner._condition:
        assert runner._condition.wait_for(lambda: runner.get(id)['status'] not in {'queued', 'running'}, TIMEOUT)
        return runner.get(id)


def receive(pipe):
    assert pipe.poll(TIMEOUT), 'lifecycle handshake did not arrive'
    return pipe.recv()


@dataclass
class GatedWorker:
    gate: object

    def __call__(self, **kwargs):
        self.gate.send((kwargs['run_id'], os.getpid(), str(kwargs['private_dir'])))
        command = self.gate.recv()
        if command == 'fail':
            raise RuntimeError(f"private debug details: {kwargs['private_dir']}")
        assert command == 'run'
        run_worker(**kwargs)


def test_actual_spawn_private_results_fifo_progress_and_idempotence(tmp_path):
    from paph.simulation.artifacts import verify
    parent, child = CTX.Pipe()
    with parent, child, running(JobRunner(tmp_path, worker=GatedWorker(child))) as runner:
        with pytest.raises(RuntimeError, match='owns'):
            JobRunner(tmp_path).start()
        assert runner.cancel('missing') is None
        first = submit(runner)
        started, pid, stage = receive(parent)
        assert started == first and pid != os.getpid()
        assert Path(stage).parent == tmp_path / '.partial'
        assert not (tmp_path / 'runs' / first).exists()
        second, third = submit(runner, 43), submit(runner, 44)
        assert [r['run_id'] for r in runner.list()] == [third, second, first]
        assert runner.cancel(second)['status'] == runner.cancel(second)['status'] == 'cancelled'
        parent.send('run')
        assert receive(parent)[0] == third  # No worker was ever started for the cancelled row.
        result = finished(runner, first)
        assert result['status'] == 'succeeded' and result['wall_time_s'] > 0
        assert result['progress'] == dict(policy_id=POLICY, completed_policies=1, total_policies=1, tick=20, total_ticks=20)
        assert not Path(stage).exists()
        assert verify(tmp_path / 'runs' / first)['status'] == 'succeeded'
        assert runner.cancel(first) == runner.cancel(first) == result
        parent.send('fail')
        failure = finished(runner, third)
        assert failure['status'] == 'failed' and failure['error'] == 'simulation_failed'
        assert str(tmp_path) not in json.dumps(failure)
        assert runner.cancel(third) == failure
        assert {p.name for p in (tmp_path / 'runs').iterdir()} == {first}


@dataclass
class PausedAtObservation:
    gate: object

    def __call__(self, **kwargs):
        report = kwargs.pop('progress')
        first = True

        def checkpoint(p):
            nonlocal first
            report(p)
            if first:
                first = False
                self.gate.send(p.tick)
                while True:
                    self.gate.recv()
                    observed = kwargs['cancelled']()
                    self.gate.send(observed)
                    if observed:
                        break

        run_worker(**kwargs, progress=checkpoint)


def test_running_cancellation_reaches_the_simulation(tmp_path):
    parent, child = CTX.Pipe()
    with parent, child, running(JobRunner(tmp_path, worker=PausedAtObservation(child))) as runner:
        id = submit(runner)
        real_tick = receive(parent)
        assert runner.cancel(id)['status'] == 'running'
        deadline = monotonic() + TIMEOUT
        while monotonic() < deadline:
            parent.send('check')
            if receive(parent):
                break
        else:
            pytest.fail('worker never observed accepted cancellation')
        outcome = finished(runner, id)
        assert outcome['status'] == 'cancelled' and outcome['progress']['tick'] == real_tick
        assert not (tmp_path / 'runs' / id).exists()


def worker_at_controlled_speed(**kwargs):
    # Only the IPC throttling clock is controlled. Every observation comes from a genuine simulation.
    import paph.api.jobs as jobs
    tick = 0
    jobs.monotonic = lambda: tick / 64
    report = kwargs.pop('progress')

    def progress(observation):
        nonlocal tick
        tick = observation.tick
        report(observation)

    run_worker(**kwargs, progress=progress)


def test_progress_burst_is_coalesced_but_last_real_tick_is_retained(tmp_path):
    with running(JobRunner(tmp_path, worker=worker_at_controlled_speed)) as runner:
        with runner._db() as db:
            db.execute('CREATE TABLE observed(payload TEXT)')
            db.execute('CREATE TRIGGER observe AFTER UPDATE OF progress ON jobs '
                       'BEGIN INSERT INTO observed VALUES(NEW.progress); END')
        result = finished(runner, submit(runner))
        assert result['status'] == 'succeeded'
        with runner._db() as db:
            points = [json.loads(r[0]) for r in db.execute('SELECT payload FROM observed ORDER BY rowid')]
        ticks = [p['tick'] for p in points if p['completed_policies'] == 0]
        assert ticks and all((b-a) / 64 >= 0.2 for a, b in zip(ticks, ticks[1:]))
        assert points[-1]['completed_policies'] == 1
        assert points[-1]['tick'] == result['progress']['total_ticks']


def fail_inside_case(**kwargs):
    from paph.benchmark import cases

    def fail(*args, **options):
        raise ArithmeticError('sensitive per-policy debug details')

    cases.run_simulation = fail
    run_worker(**kwargs)


def test_incomplete_policy_group_remains_private(tmp_path):
    with running(JobRunner(tmp_path, worker=fail_inside_case)) as runner:
        id = submit(runner)
        outcome = finished(runner, id)
        assert (outcome['status'], outcome['error']) == ('failed', 'policy_failed')
        assert not (tmp_path / 'runs' / id).exists()


class BeforePublication(JobRunner):
    def __init__(self, root):
        super().__init__(root)
        self.at_boundary = threading.Event()
        self.release = threading.Event()

    def _finish(self, row, **kwargs):
        if kwargs['completed']:
            self.at_boundary.set()
            assert self.release.wait(TIMEOUT)
        return super()._finish(row, **kwargs)


@pytest.mark.parametrize('decision', ['cancel', 'collision'])
def test_completed_private_work_not_entitled_to_publish(tmp_path, decision):
    with running(BeforePublication(tmp_path)) as runner:
        id = submit(runner)
        assert runner.at_boundary.wait(TIMEOUT)
        destination = tmp_path / 'runs' / id
        try:
            assert not destination.exists()
            if decision == 'cancel':
                assert runner.cancel(id)['status'] == runner.cancel(id)['status'] == 'running'
            else:
                destination.mkdir()
                (destination / 'unrelated').write_text('prior CLI result')
        finally:
            runner.release.set()
        row = finished(runner, id)
        if decision == 'cancel':
            assert row['status'] == 'cancelled' and not destination.exists()
        else:
            assert (row['status'], row['error']) == ('failed', 'publication_conflict')
            assert [p.name for p in destination.iterdir()] == ['unrelated']


def test_shutdown_reaps_only_its_own_uncooperative_worker_and_retains_queue(tmp_path):
    parent, child = CTX.Pipe()
    with parent, child, running(JobRunner(tmp_path, worker=GatedWorker(child))) as runner:
        active = submit(runner)
        _, pid, _ = receive(parent)  # This worker is blocked in recv(), not checking cancellation.
        with os.fdopen(os.pidfd_open(pid), 'rb', buffering=0) as handle:
            queued = submit(runner, 43)
            start = monotonic()
            runner.close()
            assert monotonic() - start < 8
            assert select.select([handle], [], [], 0)[0]  # Pinned process identity actually exited.
        assert runner.get(active)['status'] == 'cancelled'
        assert runner.get(queued)['status'] == 'queued'
    with running(JobRunner(tmp_path)) as restarted:
        assert finished(restarted, queued)['status'] == 'succeeded'
        assert not (tmp_path / 'runs' / active).exists()


def _blocked_server(root, commands, worker):
    with running(JobRunner(root, worker=worker)) as runner:
        commands.send([submit(runner, seed) for seed in (1, 2, 3)])
        commands.recv()  # Test kills the server without lifespan shutdown or finally handlers.


@dataclass
class RecordWorker:
    calls: object

    def __call__(self, **kwargs):
        self.calls.send(kwargs['run_id'])
        run_worker(**kwargs)


@contextmanager
def disposable(target, *args):
    process = CTX.Process(target=target, args=args)
    process.start()
    try:
        yield process
    finally:
        if process.is_alive():
            process.kill()
        process.join(TIMEOUT)
        assert not process.is_alive()
        process.close()


def test_killed_parent_orphan_eof_recovery_lock_and_exactly_once_fifo(tmp_path):
    commands, server_end = CTX.Pipe()
    hook, worker_end = CTX.Pipe()
    with commands, server_end, hook, worker_end, disposable(_blocked_server, tmp_path, server_end, GatedWorker(worker_end)) as api:
        active, first, second = receive(commands)
        started, pid, stage = receive(hook)
        assert started == active
        with os.fdopen(os.pidfd_open(pid), 'rb', buffering=0) as pinned, (Path(stage) / 'live.lock').open('rb') as lease:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            api.kill()
            api.join(TIMEOUT)
            # No release message or signal is sent to the worker. The owner-pipe EOF alone must stop it.
            assert select.select([pinned], [], [], TIMEOUT)[0]
            assert not (tmp_path / 'runs' / active).exists()
            # A survivor with this lease cannot safely be reaped by a new server, regardless of PID.
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with running(JobRunner(tmp_path, recovery_timeout=0.02)) as blocked:
                assert blocked.status == 'recovery_blocked'
                assert blocked.get(active)['status'] == 'running'
                assert [blocked.get(i)['status'] for i in (first, second)] == ['queued', 'queued']
                with pytest.raises(RuntimeError, match='owns'):
                    JobRunner(tmp_path).start()
        rx, tx = CTX.Pipe(duplex=False)
        with rx, tx, running(JobRunner(tmp_path, worker=RecordWorker(tx))) as restarted:
            assert restarted.status == 'ready'
            abandoned = restarted.get(active)
            assert (abandoned['status'], abandoned['error']) == ('failed', 'server_restarted')
            assert not Path(stage).exists()
            assert receive(rx) == first and receive(rx) == second
            assert [finished(restarted, i)['status'] for i in (first, second)] == ['succeeded', 'succeeded']
            assert not rx.poll() and not (tmp_path / 'runs' / active).exists()


def _crash_in_publication(root, commands):
    # Interpose *only* on the parent's publication rename. The filesystem commit has happened,
    # but SQLite's terminal transaction cannot have committed when the test receives 'renamed'.
    import paph.api.jobs as jobs
    original = jobs._rename_new

    def boundary(stage, dest):
        result = original(stage, dest)
        if dest.parent == root / 'runs':
            commands.send(('renamed', dest.name))
            commands.recv()
        return result

    jobs._rename_new = boundary
    with running(JobRunner(root)) as runner:
        commands.send(('submitted', submit(runner)))
        threading.Event().wait()


def test_reconcile_rename_before_db_commit_after_process_crash(tmp_path):
    endpoint, child = CTX.Pipe()
    with endpoint, child, disposable(_crash_in_publication, tmp_path, child) as api:
        event, id = receive(endpoint)
        assert event == 'submitted' and receive(endpoint) == ('renamed', id)
        manifest = tmp_path / 'runs' / id / 'manifest.json'
        before = manifest.stat()
        api.kill()
        api.join(TIMEOUT)
        with running(JobRunner(tmp_path)) as reconciled:
            row = reconciled.get(id)
            assert row['status'] == 'succeeded' and row['error'] is None
            assert row['wall_time_s'] == json.loads(manifest.read_text())['wall_time_s']
            assert row['progress']['completed_policies'] == row['progress']['total_policies'] == 1
            assert reconciled.cancel(id) == row and manifest.stat().st_ino == before.st_ino
            assert not list((tmp_path / '.partial').iterdir())
