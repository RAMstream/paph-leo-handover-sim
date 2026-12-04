"""Start one authorized research attempt and its read-only monitor on an already allocated machine."""
import argparse
import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
import time


def start(jobs_dir, resume):
    project = Path(__file__).resolve().parents[2]
    jobs_dir = jobs_dir.resolve()
    jobs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    current = jobs_dir / 'current'
    with (jobs_dir / '.launch.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if current.is_symlink():
            target = current.readlink()
            if target.parent != Path('.') or not target.name.startswith('paph-study-'):
                raise ValueError(f'Refusing to change unmanaged link: {current}')
        elif current.exists():
            raise ValueError(f'Refusing to replace non-link: {current}')
        now = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        run = Path(mkdtemp(prefix=f'paph-study-{now}-', dir=jobs_dir))
        print(f'Attempt: {run}', flush=True)
        env = dict(os.environ, PAPH_RUN_DIR=str(run))
        py = env.setdefault('PAPH_PYTHON', str(project / '.venv/bin/python'))
        base = dict(cwd=project, env=env, stdin=subprocess.DEVNULL, start_new_session=True, close_fds=True)
        with (run / 'service.log').open('xb') as log:
            runner = subprocess.Popen(['bash', 'scripts/cloud_job/run.sh', *(['--resume'] if resume else [])],
                                      stdout=log, stderr=log, **base)
        # The compute supervisor owns admission and the project writer lock. A failed
        # preflight must not replace the last attempt or start a second progress process.
        while True:
            try:
                state = json.loads((run / 'state.json').read_bytes())
            except FileNotFoundError:
                state = {}
            if state.get('status') == 'failed':
                raise RuntimeError(f"{state.get('error', 'Job failed')}; see {run}/service.log")
            if state and (state['stage'] != 'preflight' or state.get('status') == 'succeeded'):
                break
            if runner.poll() is not None:
                raise RuntimeError(f'Runner exited {runner.returncode}; see {run}/service.log')
            time.sleep(0.2)
        with TemporaryDirectory(dir=jobs_dir) as tmp:
            link = Path(tmp) / 'current'
            link.symlink_to(run.name)
            os.replace(link, current)
        with (run / 'telemetry.jsonl').open('xb') as output, (run / 'telemetry.err').open('xb') as errors:
            monitor = subprocess.Popen([py, 'scripts/cloud_job/status.py', str(run), '--watch', '30', '--json'],
                                       stdout=output, stderr=errors, **base)
        (run / 'monitor.pid').write_text(f'{monitor.pid}\n')
        print(f'Runner PID {runner.pid}, monitor PID {monitor.pid}; state: {current}/state.json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('jobs_dir', type=Path, help='persistent parent for all attempts and the current symlink')
    parser.add_argument('--resume', action='store_true', help='request verified reuse of published stages')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        start(args.jobs_dir, args.resume)
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
