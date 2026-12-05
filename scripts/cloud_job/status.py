"""Read one cloud supervisor's state, published work, and live Linux resource counters."""
import argparse
import fcntl
from datetime import datetime, timezone
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import shutil
import time


PROC = Path('/proc')


def iso(timestamp=None):
    return datetime.fromtimestamp(time.time() if timestamp is None else timestamp, timezone.utc).isoformat(timespec='milliseconds')


def read_json(file):
    try:
        return json.loads(file.read_bytes())
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        # Scientific manifests can be rewritten in place while still in staging.
        return None


def validation(run, observer, resources):
    completed, current = set(), []
    latest = None
    live = set(resources.get('pids', []))
    for journal in (run / observer['trials']).glob('*.jsonl'):
        pid = int(journal.stem)
        last = None
        with journal.open('rb') as stream:
            for line in stream:
                if not line.endswith(b'\n'):
                    break  # concurrently appended or interrupted record
                stamp, event, key = json.loads(line)
                last = (stamp, event, key)
                if event == 'done':
                    completed.add(json.dumps(key, sort_keys=True))
        if last:
            stamp, event, key = last
            entry = dict(at=stamp, event=event, trial=key, pid=pid)
            if latest is None or stamp > latest['at']:
                latest = entry
            if event == 'start' and pid in live:
                current.append(entry)
    return dict(unit='validation_trials', completed=len(completed), total=observer['validation_total'],
                in_flight=current, latest_event=latest)


@lru_cache(maxsize=128)
def case_status(file, mtime_ns):
    # Keep only the status, not the sometimes-large policy/configuration manifest.
    doc = read_json(file)
    return doc.get('status') if doc and doc.get('case_id') == file.parent.name else None


def artifacts(observer):
    working, output = Path(observer['working']), Path(observer['output'])
    root = working if working.is_dir() else output
    manifest = read_json(root / 'manifest.json') or {}
    progress = {}
    files = [root / 'manifest.json']
    if observer['command'] == 'benchmark' and 'expected_case_ids' in manifest and observer['profile'] != 'scaling':
        counts = {}
        for case in manifest['expected_case_ids']:
            file = root / 'cases' / case / 'manifest.json'
            try:
                key = case_status(file, file.stat().st_mtime_ns)
            except FileNotFoundError:
                continue
            if key:
                counts[key] = counts.get(key, 0) + 1
                files.append(file)
        progress = dict(unit='published_cases', completed=sum(counts.values()), total=len(manifest['expected_case_ids']),
                        by_status=counts)
    elif observer['profile'] == 'scaling':
        # Do not inject callbacks or writes between timed trials or into the RSS worker.
        files.extend(root / name for name in ('scaling_samples.csv', 'scaling.json'))
        summary = read_json(root / 'scaling.json')
        if summary:
            progress = dict(unit='measured_decisions', completed=sum(c['phases_ms']['decision_ms']['n'] for c in summary['configs']))
    elif observer['command'] == 'calibrate':
        files.extend(root / name for name in ('validation/predictor.json', 'validation/metrics.json',
                     'validation/scores.json', 'selection.json', 'predictor.json', 'observations.json'))
    latest = None
    for file in files:
        try:
            candidate = file.stat().st_mtime_ns, file
        except FileNotFoundError:
            continue
        latest = max(latest, candidate) if latest else candidate
    result = dict(profile=observer['profile'], command=observer['command'], published=output.is_dir())
    if latest:
        result['latest_file'] = {'at': iso(latest[0] / 1e9), 'path': str(latest[1].relative_to(root))}
    if progress:
        result['progress'] = progress
    return result


def _proc_stat(pid):
    fields = (PROC / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()
    # proc_pid_stat(5) fields 3, 14, 15, 22, 24; comm may contain spaces or ')'.
    return fields[0], int(fields[11]) + int(fields[12]), int(fields[19]), int(fields[21])


def supervisor_identity(pid, sample=None):
    return dict(boot_id=(PROC / 'sys/kernel/random/boot_id').read_text().strip(),
                pid1_start_ticks=_proc_stat(1)[2],
                supervisor_start_ticks=(sample or _proc_stat(pid))[2])


def stat(pid):
    try:
        return _proc_stat(pid)
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None


def tree(pid):
    found, pending = {}, [pid]
    while pending:
        current = pending.pop()
        sample = stat(current)
        if not sample or current in found or sample[0] == 'Z':
            continue
        found[current] = sample
        # A process-pool manager thread can spawn workers independently of the main thread.
        for children in (PROC / str(current) / 'task').glob('*/children'):
            try:
                pending.extend(map(int, children.read_text().split()))
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
    return found


def _mount_path(field):
    # mountinfo encodes space, tab, newline and backslash as octal escapes.
    return Path(re.sub(r'\\(040|011|012|134)', lambda m: chr(int(m[1], 8)), field))


def _controller_mounts(pid):
    groups = {key: Path(path) for line in (PROC / str(pid) / 'cgroup').read_text().splitlines()
              for _, controllers, path in [line.split(':', 2)] for key in controllers.split(',')
              if key in ('', 'cpu', 'memory')}
    found = set()
    for row in (PROC / 'self/mountinfo').read_text().splitlines():
        mount, device = row.split(' - ', 1)
        fs, _, opts = device.split()[:3]
        keys = {''} if fs == 'cgroup2' else set(opts.split(',')) if fs == 'cgroup' else set()
        for key in groups.keys() & keys:
            base, at = map(_mount_path, mount.split()[3:5])
            path = groups[key]
            if not path.is_absolute() or '..' in path.parts:
                continue
            if path.is_relative_to(base):
                leaf = at / path.relative_to(base)
            else:
                # /proc can show namespace-relative membership but mountinfo
                # the host subtree root. Verify membership before using this mount.
                leaf = at / path.relative_to('/')
                try:
                    with (leaf / 'cgroup.procs').open() as procs:
                        if not any(line.strip() == str(pid) for line in procs):
                            continue
                except (FileNotFoundError, NotADirectoryError):
                    continue
            if leaf.is_dir():
                found.add(key)
                yield key, leaf, at, base == Path('/')
    # On hybrid hosts /proc can report 0:: even when only v1 is mounted inside
    # the container. A controller attached to v1 cannot also limit it via v2.
    required = groups.keys() - {''}
    if '' in groups and not {'cpu', 'memory'} <= required:
        required.add('')
    if not found or not required <= found:
        raise ValueError(f'Cannot resolve cgroup mounts for PID {pid}')


def _cgroup_limits(pid, counters=None):
    cpu, memory = [], []
    for key, leaf, at, hierarchy_root in _controller_mounts(pid):
        node = leaf
        while True:
            def value(name):
                try:
                    text = (node / name).read_text().strip()
                except FileNotFoundError:
                    if key and not (node == at and hierarchy_root):
                        raise
                    return None
                if counters is not None and node == leaf:
                    counters[name] = text
                return text

            if key == '':
                limit = value('cpu.max')
                if limit is not None:
                    quota, period = limit.split()
                    if quota != 'max':
                        cpu.append(int(quota) / int(period))
                limit = value('memory.max')
                if limit not in ('max', None):
                    memory.append(int(limit))
                if counters is not None and node == leaf:
                    value('memory.current')
            elif key == 'cpu':
                quota, period = value('cpu.cfs_quota_us'), value('cpu.cfs_period_us')
                if quota is not None and int(quota) >= 0:
                    cpu.append(int(quota) / int(period))
            else:
                limit = value('memory.limit_in_bytes')
                if limit is not None:
                    memory.append(int(limit))
                if counters is not None and node == leaf:
                    value('memory.usage_in_bytes')
            if node == at:
                break
            node = node.parent
    return min(cpu, default=None), min(memory, default=None)


def require_capacity(jobs, min_memory_gib):
    """Check hard allocation limits, not transient free memory or host CPU count."""
    if min_memory_gib is not None:
        min_memory_gib = float(min_memory_gib)
        if not math.isfinite(min_memory_gib) or min_memory_gib < 0:
            raise ValueError('PAPH_MIN_MEMORY_GIB must be finite and nonnegative')
    pid = os.getpid()
    affinity = len(os.sched_getaffinity(pid))
    quota, limit = _cgroup_limits(pid)
    cores = min(affinity, quota) if quota is not None else affinity
    total = next(int(line.split()[1]) * 1024 for line in (PROC / 'meminfo').read_text().splitlines()
                 if line.startswith('MemTotal:'))
    memory = min(limit, total) if limit is not None else total
    problems = []
    if jobs > cores:
        quota_text = 'unlimited' if quota is None else f'{quota:g}'
        problems.append(f'insufficient CPU: requested {jobs} jobs, effective {cores:g} cores '
                        f'(cgroup quota {quota_text}, affinity {affinity})')
    if min_memory_gib is not None and memory / 2**30 < min_memory_gib:
        problems.append(f'insufficient memory: requested {min_memory_gib:g} GiB, effective {memory / 2**30:g} GiB')
    if problems:
        raise ValueError('; '.join(problems))
    return dict(affinity_cpus=affinity, quota_cpus=quota, effective_cpus=cores,
                effective_memory_bytes=memory, min_memory_gib=min_memory_gib)


def cgroup(pid):
    counters = {}
    try:
        _cgroup_limits(pid, counters)
        return counters
    except (OSError, ValueError):
        return {}


def _presence(pid, started_at, identity, run):
    try:
        sample = _proc_stat(pid)
    except (FileNotFoundError, ProcessLookupError):
        return False, 'supervisor PID missing'
    if sample[0] in ('Z', 'X'):
        return False, 'supervisor PID exited'
    if identity is not None:
        if identity != supervisor_identity(pid, sample):
            return False, 'supervisor or container identity changed'
    else:
        if started_at:
            boot = next(int(s.split()[1]) for s in (PROC / 'stat').read_text().splitlines() if s.startswith('btime '))
            if boot + sample[2] / os.sysconf('SC_CLK_TCK') > datetime.fromisoformat(started_at).timestamp() + 2:
                return False, 'supervisor PID reused'
        # Older runners held this exclusive lock throughout their lifetime.
        try:
            with (run / '.state.lock').open('rb') as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return False, 'supervisor no longer holds its state lock'
        except (BlockingIOError, FileNotFoundError):
            pass
    return True, None


def processes(pid, started_at, identity, run):
    try:
        alive, reason = _presence(pid, started_at, identity, run)
    except OSError as exc:
        return dict(runner_alive=None, reason=f'cannot verify supervisor: {exc.strerror}')
    if not alive:
        return dict(runner_alive=False, reason=reason)
    hz = os.sysconf('SC_CLK_TCK')
    first = tree(pid)
    start = time.monotonic()
    time.sleep(0.35)
    last = tree(pid)
    elapsed = time.monotonic() - start
    if pid not in last or pid not in first:
        try:
            alive, reason = _presence(pid, started_at, identity, run)
        except OSError as exc:
            reason = f'cannot verify supervisor: {exc.strerror}'
            alive = None
        return dict(runner_alive=False if alive is False else None, reason=reason or 'process sample unavailable')
    if last[pid][2] != first[pid][2] or (identity is not None and last[pid][2] != identity['supervisor_start_ticks']):
        return dict(runner_alive=False, reason='supervisor PID changed during sample')
    workers, busy = [], []
    ticks = 0
    for p, (_, cpu, birth, _) in last.items():
        try:
            cmd = (PROC / str(p) / 'cmdline').read_bytes()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        is_worker = b'from multiprocessing.spawn import spawn_main' in cmd and b'--multiprocessing-fork' in cmd
        if is_worker:
            workers.append(p)
        if p in first and first[p][2] == birth:
            delta = cpu - first[p][1]
            ticks += delta
            if is_worker and delta:
                busy.append(p)
    return dict(runner_alive=True, pids=sorted(last), pool_workers=len(workers), sampled_busy_pool_workers=len(busy),
                tree_cpu_cores=round(ticks / hz / elapsed, 2), sample_seconds=round(elapsed, 3),
                tree_summed_rss_bytes=sum(v[3] for v in last.values()) * os.sysconf('SC_PAGE_SIZE'), cgroup=cgroup(pid))


def snapshot(run):
    state = read_json(run / 'state.json')
    if state is None:
        return dict(observed_at=iso(), state=None)
    observed = state['status']
    resources = {}
    if observed == 'running':
        resources = processes(state['pid'], state.get('started_at'), state.get('supervisor_identity'), run)
        if resources['runner_alive'] is not True:
            observed = 'interrupted' if resources['runner_alive'] is False else 'unknown'
            # The supervisor may have published its terminal state and exited
            # during the live sample. Don't announce an interruption in that case.
            latest = read_json(run / 'state.json')
            if latest is not None and latest['status'] != 'running':
                state, observed, resources = latest, latest['status'], {}
    data = dict(observed_at=iso(), observed_status=observed, state=state, resources=resources,
                project_disk_free_bytes=shutil.disk_usage('.').free)
    if order := state.get('stage_order'):
        saved = set()
        for path in (run / 'checkpoints').glob('*.receipt.json'):
            stage = path.name.removesuffix('.receipt.json')
            if stage not in order or path.is_symlink() or not path.is_file():
                continue
            receipt = read_json(path)
            if isinstance(receipt, dict) and receipt.get('stage') == stage and receipt.get('status') == 'succeeded':
                saved.add(stage)
        data['checkpoint_stages'] = [stage for stage in order if stage in saved]
    observer = read_json(run / 'observer.json')
    if observer and state.get('stage') == observer['stage']:
        attempt_start = state.get('stage_started_at')
        if not attempt_start or datetime.fromisoformat(observer['started_at']) >= datetime.fromisoformat(attempt_start):
            work = data['work'] = artifacts(observer)
            if 'trials' in observer:
                work['progress'] = validation(run, observer, resources)
    return data


def display(data):
    state = data['state']
    if state is None:
        return f"{data['observed_at']}  state.json unavailable"
    lines = [f"{data['observed_at']}  observed={data['observed_status']}  stored={state['status']}  "
             f"stage={state.get('stage')}  pid={state.get('pid')}",
             f"started={state.get('started_at')}  stage_started={state.get('stage_started_at')}  "
             f"project_disk_free={data['project_disk_free_bytes'] / 2**30:.1f} GiB"]
    if 'checkpoint_stages' in data:
        stages = data['checkpoint_stages']
        lines.append(f"stage_checkpoints={len(stages)}/{len(state['stage_order'])}  "
                     f"latest={stages[-1] if stages else 'none'}")
    for key in ('ended_at', 'exit_code', 'error'):
        if state.get(key) is not None:
            lines.append(f'{key}={state[key]}')
    res = data['resources']
    if res.get('runner_alive'):
        lines.append(f"pool_workers={res['pool_workers']} ({res['sampled_busy_pool_workers']} used CPU during sample)  "
                     f"tree_cpu={res['tree_cpu_cores']} cores  summed_RSS={res['tree_summed_rss_bytes'] / 2**30:.2f} GiB")
        cg = res['cgroup']
        used = cg.get('memory.current', cg.get('memory.usage_in_bytes', ''))
        limit = cg.get('memory.max', cg.get('memory.limit_in_bytes', ''))
        if used.isdecimal() and limit.isdecimal() and int(limit) < 2**60:
            lines.append(f"cgroup_memory={int(used) / 2**30:.2f}/{int(limit) / 2**30:.1f} GiB (includes cache)")
    elif res:
        lines.append(res['reason'])
    work = data.get('work', {})
    if work:
        lines.append(f"{work['command']} {work['profile']}  output_published={work['published']}")
    progress = work.get('progress', {})
    if progress:
        suffix = f"/{progress['total']}" if 'total' in progress else ''
        lines.append(f"{progress['unit']}={progress['completed']}{suffix}" +
                     (f" {progress['by_status']}" if 'by_status' in progress else ''))
        event = progress.get('latest_event')
        if event:
            lines.append(f"{event['at']} trial {event['event']} {event['trial']} (pid={event['pid']})")
    if 'latest_file' in work:
        lines.append(f"{work['latest_file']['at']} file {work['latest_file']['path']}")
    return '\n'.join(lines)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('run_dir', type=Path)
    cli.add_argument('--watch', type=float, metavar='SECONDS')
    cli.add_argument('--json', action='store_true', help='one JSON object per snapshot')
    args = cli.parse_args()
    if not args.run_dir.is_absolute() or not args.run_dir.is_dir():
        cli.error('run_dir must be an existing absolute directory')
    if args.watch is not None and not (math.isfinite(args.watch) and args.watch > 0):
        cli.error('--watch requires a positive finite interval')
    try:
        while True:
            data = snapshot(args.run_dir)
            print(json.dumps(data) if args.json else display(data), flush=True)
            if not args.watch or data.get('observed_status') in ('succeeded', 'failed', 'interrupted'):
                return
            time.sleep(args.watch)
    except KeyboardInterrupt:
        return


if __name__ == '__main__':
    main()
