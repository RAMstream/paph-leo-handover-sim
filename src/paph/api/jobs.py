"""Single-owner FIFO simulation queue for a local Linux artifact store."""
from __future__ import annotations

from contextlib import closing, contextmanager, ExitStack
import ctypes
from dataclasses import asdict
from datetime import datetime, timezone
import fcntl
import json
import logging
import multiprocessing as mp
from multiprocessing.connection import wait
from multiprocessing.reduction import DupFd
import os
from pathlib import Path
import shutil
import sqlite3
import threading
from time import monotonic, sleep
from uuid import uuid4

from paph.io import read_json

_LOG = logging.getLogger(__name__)
_PUBLIC = 'run_id, request, status, created_at, progress, error, wall_time_s'
_SCHEMA = '''CREATE TABLE IF NOT EXISTS jobs (
    seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
    request TEXT NOT NULL, config TEXT NOT NULL, calibration TEXT,
    status TEXT NOT NULL CHECK(status IN ('queued','running','cancelled','succeeded','failed')),
    owner TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0, progress TEXT, error TEXT, wall_time_s REAL
)'''


def _json(value):
    return json.dumps(value, allow_nan=False, separators=(',', ':'))


def _rename_new(source: Path, destination: Path) -> None:
    # os.rename can replace an empty directory created by another publisher after an existence check.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    at_fdcwd, rename_noreplace = -100, 1
    if rename(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), rename_noreplace):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _item(row):
    if row is None:
        return None
    return {**json.loads(row['request']), 'run_id': row['run_id'], 'status': row['status'],
            'created_at': row['created_at'], 'progress': json.loads(row['progress']) if row['progress'] else None,
            'error': row['error'], 'wall_time_s': row['wall_time_s']}


def run_worker(*, run_id, request, config, calibration, private_dir, progress, cancelled):
    # Import the scientific stack in the child, after its lifetime is bound to the owner.
    from paph.benchmark.cases import execute_case
    from paph.config import ExperimentConfig

    execute_case(ExperimentConfig.model_validate(config), request['policy_ids'], private_dir / 'result',
                 run_id=run_id, calibration=calibration, progress=progress, cancelled=cancelled)


def _receive_lease(descriptor):
    # Keep this raw descriptor until process exit, including Python's non-daemon thread shutdown.
    fd = descriptor.detach()
    os.set_inheritable(fd, False)
    return fd


class _InheritedLease:
    """Transfer the *already locked* open-file description through spawn, without an unlock gap."""

    def __init__(self, fd):
        self.fd = fd

    def __reduce__(self):
        return _receive_lease, (DupFd(self.fd),)


def _worker_main(worker, _lease_fd, owner_rx, updates_tx, args):
    with updates_tx:  # The watchdog retains its read end until process exit.
        cancel = threading.Event()

        def watch_owner():
            try:
                while True:
                    owner_rx.recv_bytes()  # The sole command is cooperative cancellation.
                    cancel.set()
            except (EOFError, OSError):
                # The owner, not this worker, is responsible for cleanup and publication.
                os._exit(73)

        threading.Thread(target=watch_owner, name='paph-owner-watch', daemon=True).start()
        last_sent = float('-inf')
        latest = None

        def progress(observation):
            nonlocal latest, last_sent
            latest = observation
            now = monotonic()
            if now - last_sent >= 0.2:
                updates_tx.send(('progress', asdict(latest)))
                last_sent = now

        try:
            worker(**args, progress=progress, cancelled=cancel.is_set)
        except Exception:
            if not cancel.is_set():
                _LOG.exception('worker_failed run=%s', args['run_id'])
            updates_tx.send(('failed', None))
        else:
            # Carry the last actual observation even if the entire run took less than 200 ms.
            updates_tx.send(('done', asdict(latest) if latest is not None else None))


def _reap(process):
    if process.is_alive():
        process.terminate()
        process.join(0.5)
    if process.is_alive():
        process.kill()
        process.join(1)
    return not process.is_alive()


class JobRunner:
    def __init__(self, root: Path, *, worker=run_worker, recovery_timeout=5.0):
        self.root = Path(root).resolve()
        self._stages = self.root / '.partial'
        self._runs = self.root / 'runs'
        self._database = self.root / 'jobs.sqlite3'
        self._worker = worker
        self._recovery_timeout = recovery_timeout
        self._ctx = mp.get_context('spawn')
        self._condition = threading.Condition()
        self._lifecycle = threading.Lock()
        self._store_lock = self._thread = self._active = self._stop_at = None
        self.status = 'ready'

    @contextmanager
    def _db(self, *, write=False):
        with closing(sqlite3.connect(self._database, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            with db:
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db

    def start(self):
        with self._lifecycle, self._condition:
            if self._store_lock is not None:
                return
            self.root.mkdir(parents=True, exist_ok=True)
            lock = (self.root / '.runner.lock').open('ab')
            try:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise RuntimeError('A runner already owns this artifact store') from None
                for path in (self._stages, self._runs):
                    if path.is_symlink():
                        raise ValueError('Invalid managed store directory')
                    path.mkdir(mode=0o700 if path == self._stages else 0o755, exist_ok=True)
                with self._db() as db:
                    db.execute('PRAGMA journal_mode=WAL')
                    db.execute(_SCHEMA)
                    db.execute('CREATE INDEX IF NOT EXISTS queue ON jobs(status,seq)')
                self.status = 'ready' if self._recover() else 'recovery_blocked'
                self._stop_at = None
                self._store_lock = lock
                if self.status == 'ready':
                    self._thread = threading.Thread(target=self._serve, name='paph-fifo', daemon=True)
                    self._thread.start()
            except BaseException:
                self._store_lock = None
                lock.close()
                raise

    def _stage(self, row):
        return self._stages / f"{row['run_id']}-{row['owner']}"

    def _recover(self):
        with self._db() as db:
            rows = db.execute("SELECT run_id,owner FROM jobs WHERE status='running'").fetchall()
        deadline = monotonic() + self._recovery_timeout
        for row in rows:
            stage = self._stage(row)
            if stage.is_dir():
                with (stage / 'live.lock').open('ab') as lock:
                    while True:
                        try:
                            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            remaining = deadline - monotonic()
                            if remaining <= 0:
                                return False
                            sleep(min(0.05, remaining))
            self._finish(row, completed=False, recovery=True)
        # A crash after the terminal transaction may leave only its private staging directory.
        for stage in self._stages.iterdir():
            with self._db() as db:
                row = db.execute('SELECT run_id,owner FROM jobs WHERE run_id=? AND status NOT IN (\'queued\',\'running\')',
                                 (stage.name[:36],)).fetchone()
            if row is not None and self._stage(row) == stage:
                shutil.rmtree(stage)
        return True

    def _require_ready(self):
        if self.status != 'ready' or self._store_lock is None or self._stop_at is not None:
            from paph.api.errors import ApiError
            raise ApiError(503, 'runner_unavailable', 'The simulation runner is unavailable.')

    def submit(self, request: dict, config: dict, calibration: Path | None) -> dict:
        run_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        with self._condition:
            self._require_ready()
            with self._db(write=True) as db:
                db.execute('INSERT INTO jobs(run_id,created_at,request,config,calibration,status) VALUES(?,?,?,?,?,\'queued\')',
                           (run_id, now, _json(request), _json(config), str(calibration) if calibration else None))
                row = db.execute(f'SELECT {_PUBLIC} FROM jobs WHERE run_id=?', (run_id,)).fetchone()
            self._condition.notify_all()
        return _item(row)

    def get(self, id: str) -> dict | None:
        with self._db() as db:
            return _item(db.execute(f'SELECT {_PUBLIC} FROM jobs WHERE run_id=?', (id,)).fetchone())

    def list(self) -> list[dict]:
        with self._db() as db:
            return [_item(r) for r in db.execute(f'SELECT {_PUBLIC} FROM jobs ORDER BY seq DESC')]

    def _signal(self, id):
        if self._active and self._active[0] == id:
            try:
                self._active[1].send_bytes(b'C')
            except OSError:
                pass  # Worker has already stopped; the DB cancellation still wins before publication.

    def cancel(self, id: str) -> dict | None:
        with self._condition:
            if self._store_lock is None or self._stop_at is not None:
                self._require_ready()
            with self._db(write=True) as db:
                db.execute("UPDATE jobs SET status='cancelled',cancel_requested=1 WHERE run_id=? AND status='queued'", (id,))
                changed = db.execute("UPDATE jobs SET cancel_requested=1 WHERE run_id=? AND status='running' "
                                     'AND cancel_requested=0', (id,)).rowcount
                if changed and self.status == 'recovery_blocked':
                    self._require_ready()  # Roll back: there may already be a committed filesystem publication.
                row = db.execute(f'SELECT {_PUBLIC} FROM jobs WHERE run_id=?', (id,)).fetchone()
            if changed:
                self._signal(id)
            self._condition.notify_all()
            return _item(row)

    def close(self):
        with self._lifecycle:
            with self._condition:
                if self._store_lock is None:
                    return
                self._stop_at = monotonic() + 2.0
                if self._thread is not None and self.status == 'ready':
                    with self._db(write=True) as db:
                        db.execute("UPDATE jobs SET cancel_requested=1 WHERE status='running'")
                    if self._active:
                        self._signal(self._active[0])
                self._condition.notify_all()
            if self._thread is not None:
                self._thread.join()
            with self._condition:
                self._thread = None
                self._store_lock.close()
                self._store_lock = None

    def _claim(self):
        with self._db(write=True) as db:
            row = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY seq LIMIT 1").fetchone()
            if row is None:
                return None
            token = uuid4().hex
            db.execute("UPDATE jobs SET status='running',owner=? WHERE seq=? AND status='queued'", (token, row['seq']))
            return dict(row) | {'owner': token}

    def _serve(self):
        try:
            while True:
                with self._condition:
                    while self._stop_at is None:
                        row = self._claim()
                        if row is not None:
                            self._condition.notify_all()
                            break
                        self._condition.wait()
                    else:
                        return
                try:
                    completed = self._execute(row)
                except Exception:
                    _LOG.exception('job_launch_or_transport_failed run=%s', row['run_id'])
                    completed = False
                if self.status == 'recovery_blocked':
                    return
                self._finish(row, completed=completed)
        except Exception:
            # In particular a DB/rename failure must be reconciled, never followed by another launch.
            _LOG.exception('runner_requires_recovery')
            with self._condition:
                self.status = 'recovery_blocked'
                self._condition.notify_all()

    def _execute(self, row):
        id = row['run_id']
        stage = self._stage(row)
        stage.mkdir(mode=0o700)
        args = dict(run_id=id, request=json.loads(row['request']), config=json.loads(row['config']),
                    calibration=Path(row['calibration']) if row['calibration'] else None, private_dir=stage)
        with ExitStack() as stack:
            owner_rx, owner_tx = self._ctx.Pipe(duplex=False)
            updates_rx, updates_tx = self._ctx.Pipe(duplex=False)
            for pipe in (owner_rx, owner_tx, updates_rx, updates_tx):
                stack.enter_context(pipe)
            with (stage / 'live.lock').open('ab') as lease:
                fcntl.flock(lease, fcntl.LOCK_EX)
                process = self._ctx.Process(target=_worker_main, name=f'paph-{id}', args=(
                    self._worker, _InheritedLease(lease.fileno()), owner_rx, updates_tx, args))
                process.start()
            owner_rx.close()
            updates_tx.close()
            try:
                with self._condition:
                    self._active = (id, owner_tx)
                    with self._db() as db:
                        if db.execute('SELECT cancel_requested FROM jobs WHERE run_id=?', (id,)).fetchone()[0]:
                            self._signal(id)
                completed = False
                watched = [process.sentinel, updates_rx]
                while watched:
                    if self._stop_at is not None and monotonic() >= self._stop_at:
                        return False  # Reaped below, without touching any other PID.
                    for ready in wait(watched, timeout=0.2):
                        if ready == process.sentinel:
                            watched.remove(ready)
                        else:
                            try:
                                kind, payload = updates_rx.recv()
                            except EOFError:
                                watched.remove(updates_rx)
                                continue
                            if kind in ('progress', 'done') and payload is not None:
                                with self._db(write=True) as db:
                                    db.execute("UPDATE jobs SET progress=? WHERE run_id=? AND owner=? AND status='running'",
                                               (_json(payload), id, row['owner']))
                            if kind == 'done':
                                completed = True
                process.join()
                return completed and process.exitcode == 0
            finally:
                with self._condition:
                    self._active = None
                if _reap(process):
                    process.close()
                else:
                    self.status = 'recovery_blocked'  # Retain its running row and stage for lock-based recovery.

    def _finish(self, row, *, completed, recovery=False):
        id, token = row['run_id'], row['owner']
        stage = self._stage(row)
        result, receipt, destination = stage / 'result', stage / 'publishing', self._runs / id
        manifest, error = None, 'server_restarted' if recovery else 'simulation_failed'
        # A hard link identifies this exact staged manifest, not just another CLI run with the same ID.
        # It survives a parent crash between directory rename and SQLite COMMIT.
        published = (recovery and not result.exists() and receipt.is_file() and (destination / 'manifest.json').is_file()
                     and receipt.samefile(destination / 'manifest.json'))
        if completed or published:
            try:
                doc = read_json(receipt if published else result / 'manifest.json')
                if (doc['schema_version'], doc['kind'], doc['run_id']) != (2, 'run', id):
                    raise ValueError('Incorrect private result identity')
                if doc['status'] == 'succeeded':
                    manifest = doc
                else:
                    error = 'policy_failed'
            except (OSError, ValueError, KeyError, TypeError):
                _LOG.exception('invalid_private_manifest run=%s', id)
        with self._condition:
            with self._db(write=True) as db:
                current = db.execute("SELECT cancel_requested FROM jobs WHERE run_id=? AND owner=? AND status='running'",
                                     (id, token)).fetchone()
                if current is None:
                    return
                wall = None
                if current['cancel_requested'] and not published:
                    status, error = 'cancelled', None
                elif manifest is None:
                    status = 'failed'
                else:
                    status, error, wall = 'succeeded', None, manifest['wall_time_s']
                    if not published:
                        os.link(result / 'manifest.json', receipt)
                        try:
                            _rename_new(result, destination)
                        except FileExistsError:
                            status, error, wall = 'failed', 'publication_conflict', None
                db.execute("UPDATE jobs SET status=?,error=?,wall_time_s=? WHERE run_id=? AND owner=? AND status='running'",
                           (status, error, wall, id, token))
            self._condition.notify_all()
        if stage.exists():
            shutil.rmtree(stage)
