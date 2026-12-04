"""Single-factor measurements of one risk-aware decision on a frozen public briefing."""
from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import asdict, dataclass, replace
from itertools import chain
from multiprocessing import get_context
from pathlib import Path
from time import perf_counter_ns
from typing import NamedTuple

import numpy as np

from paph.config import ExperimentConfig, SelectorConfig, scenario_config
from paph.environment.scenario import ScenarioWorld, build_world
from paph.environment.traffic import TrafficQueues
from paph.execution.admission import Admission
from paph.execution.handover import HandoverState, next_boundary
from paph.execution.scheduler import schedule
from paph.io import file_hash, fingerprint, write_json
from paph.planning.calibration import load_calibration
from paph.planning.predictor import RollingPredictor
from paph.policies.base import build_selector
from paph.simulation.engine import _Runtime
from paph.simulation.types import DecisionSnapshot


class _Point(NamedTuple):
    U: int
    H: int
    K: int

    @property
    def id(self) -> str:
        return f'U{self.U}-H{self.H}-K{self.K}'


_PHASES = ('prediction_ms', 'path_generation_ms', 'solve_ms', 'admission_schedule_ms', 'decision_ms')
_POLICY = 'risk_aware_mpc'
_PREROLL = 'strongest_signal'


def _integer(value: object, minimum: int, name: str) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f'{name} must be an integer >= {minimum}')
    return value


def _points(profile: dict) -> tuple[_Point, ...]:
    if set(profile['base']) != set(_Point._fields) or set(profile['factors']) != set(_Point._fields):
        raise ValueError('scaling base and factors must each specify U, H, K')
    base = _Point(*(_integer(profile['base'][a], 1, a) for a in _Point._fields))
    points = {base: None}
    for axis in _Point._fields:
        values = profile['factors'][axis]
        if not values:
            raise ValueError(f'empty {axis} sweep')
        for value in values:
            points[base._replace(**{axis: _integer(value, 1, axis)})] = None
    return tuple(points)


def _rotation(points: tuple[_Point, ...], rounds: int):
    for r in range(rounds):
        for slot in range(len(points)):
            yield r, slot, points[(slot + r) % len(points)]


@dataclass(slots=True)
class _Frozen:
    cfg: SelectorConfig
    snapshot: DecisionSnapshot
    predictor: RollingPredictor
    states: dict[str, HandoverState]
    queues: dict[str, TrafficQueues]
    floors: dict[str, float]
    debts: dict[str, float]
    snapshot_id: str


def _freeze(cfg: ExperimentConfig, world: ScenarioWorld, tick: int) -> _Frozen:
    # Use the ordinary engine to establish associations, queues and causal AR state.
    # The frontier below is the tick boundary *after* settlement but before proposing.
    runtime = _Runtime(cfg, world)
    public = cfg.selector_config()
    bootstrap = build_selector(_PREROLL, public)
    for t in range(tick):
        runtime.tick(t, bootstrap, lambda: None)
    frame = world.frame(tick)
    for queues in runtime.queues.values():
        queues.expire(frame.time_s)
    rates = world.arrival_rates_bps[tick]
    floors = runtime._enqueue(tick, frame.time_s, rates)
    debts = runtime._debt()
    runtime.admission.settle(frame.time_s, frame, floors, debts, runtime.decision_index)
    snapshot = runtime._snapshot(frame, rates, floors)
    runtime.predictor.observe(snapshot)
    identity = fingerprint({'cfg': cfg.model_dump(mode='json'), 'tick': tick,
                            'decision_index': snapshot.decision_index,
                            'terminals': [asdict(ue) for ue in snapshot.terminals],
                            'states': [asdict(state) for state in runtime.states.values()],
                            'background_load': frame.background_load.tolist(),
                            'attenuation_db': frame.site_attenuation_db.tolist(),
                            'satellite_fault': frame.satellite_fault.tolist(),
                            'gateway_fault': frame.gateway_fault.tolist(),
                            'gateway_capacity_bps': frame.gateway_capacity_bps.tolist()})
    # Do not retain the simulated world, future exogenous series or trace recorder.
    return _Frozen(public, snapshot, runtime.predictor, runtime.states, runtime.queues, floors, debts, identity)


def _prepare(profile: dict, populations: Iterable[int], calibration: Path, digest: str) -> dict[int, _Frozen]:
    sizes = sorted(set(populations))
    scenario = profile['scenario_id']
    tick = _integer(profile['snapshot_tick'], 0, 'snapshot_tick')
    base = scenario_config(scenario, terminal_count=sizes[-1], overrides={
        'phase_s': profile['phase_s'], 'seed': profile['seed'],
        'horizon_steps': max(profile['base']['H'], *profile['factors']['H']),
        'candidate_limit': profile['base']['K'],
        'planning': {'budget_mode': 'research', 'risk_quantile': profile['risk_quantile']},
    })
    if tick % round(base.dt_plan / base.dt_sim):
        raise ValueError('snapshot_tick must be a periodic decision boundary')
    cfg = base.model_copy(update={'duration_s': (tick + 1) * base.dt_sim})
    world = build_world(cfg)
    world = replace(world, calibration=load_calibration(calibration, world.geometry, cfg, expected_hash=digest))
    result = {}
    for size in sizes:
        terminals = (cfg.terminals if size == sizes[-1] else scenario_config(scenario, terminal_count=size).terminals)
        ids = tuple(ue.id for ue in terminals)
        if ids != world.terminal_ids[:size]:
            raise ValueError('population sweep requires stable nested UE IDs')
        subset = (world if size == sizes[-1] else replace(world, terminal_ids=ids,
                                                           arrival_rates_bps=world.arrival_rates_bps[:, :size]))
        result[size] = _freeze(cfg.model_copy(update={'terminals': terminals}), subset, tick)
    return result


def _decision(frozen: _Frozen, point: _Point, *, rss: bool = False) -> dict:
    cfg = frozen.cfg.model_copy(update={'horizon_steps': point.H, 'candidate_limit': point.K})
    # Only admission mutates the pre-decision state. schedule() reads queues; the
    # outcome is not fed back. A new selector prevents a previous sample becoming a tail.
    states = {uid: replace(state) for uid, state in frozen.states.items()}
    admission = Admission(states, cfg.execution)
    selector = build_selector(_POLICY, cfg)
    snapshot = frozen.snapshot
    tick, now, frame = snapshot.tick, snapshot.time_s, snapshot.frame
    if rss:
        # Linux selector 5 resets only this fresh process's RSS high-water mark.
        # Without it a temporary used to build geometry could dominate decision peak.
        Path('/proc/self/clear_refs').write_text('5\n')
        baseline = _rss_kib('VmRSS')
    start = perf_counter_ns()
    forecast = frozen.predictor.forecast(tick, point.H, sample=True)
    predicted = perf_counter_ns()
    batch = selector.propose(snapshot, forecast)
    proposed = perf_counter_ns()
    admission.apply(batch.proposals, frame, now, snapshot.decision_index, frozen.floors, frozen.debts, tick=tick)
    end = next_boundary(now, (tick + 1) * cfg.dt_sim, chain(
        (t for s in states.values() for t in (s.confirm_at_s, s.interrupted_until_s)),
        (t for q in frozen.queues.values() for t in (q.critical.next_expiry, q.normal.next_expiry))))
    allocation = schedule(states, frame, now, end, frozen.queues, admission.reservations(frame, frozen.floors),
                          critical_only=admission.active_shortage(frame, frozen.floors))
    finish = perf_counter_ns()
    if rss:
        peak = _rss_kib('VmHWM')
        return {'baseline_rss_kib': baseline, 'peak_rss_kib': peak, 'incremental_peak_kib': peak - baseline,
                'snapshot_id': frozen.snapshot_id}
    return {'prediction_ms': (predicted - start) / 1e6, 'path_generation_ms': batch.timing_ms['path_generation_ms'],
            'solve_ms': batch.timing_ms['solve_ms'], 'admission_schedule_ms': (finish - proposed) / 1e6,
            'decision_ms': (finish - start) / 1e6, 'proposal_count': len(batch.proposals),
            'fallback_used': batch.diagnostics['fallback_used'], 'solver_stages': len(batch.diagnostics['stages']),
            'segment_s': end - now, 'scheduled_critical_bits': sum(allocation.critical_bits.values()),
            'scheduled_normal_bits': sum(allocation.normal_bits.values())}


def _rss_kib(field: str) -> int:
    with Path('/proc/self/status').open() as stream:
        for line in stream:
            if line.startswith(field + ':'):
                _, value, unit = line.split()
                if unit == 'kB':  # Linux procfs kB = 1024 bytes
                    return int(value)
                break
    raise RuntimeError(f'Linux procfs {field} unavailable; cannot measure scaling RSS')


def _memory(profile: dict, calibration: Path, digest: str, point: _Point) -> dict:
    frozen = _prepare(profile, [point.U], calibration, digest)[point.U]
    return _decision(frozen, point, rss=True)


def _statistics(values: list[float]) -> dict:
    median, p95, p99 = np.percentile(values, [50, 95, 99], method='linear')
    return {'n': len(values), 'median': float(median), 'p95': float(p95), 'p99': float(p99), 'max': max(values)}


def run_scaling(stage: Path, calibration: Path, profile: dict) -> dict:
    """Write raw compute-only timings and their summary into the caller's unpublished stage.

    The caller validates the research selection and supplies its risk_quantile. H/K
    are the explicit sweep, not the validation winners. Nothing is rerun on summarize.
    """
    warmup = _integer(profile['warmup'], 0, 'warmup')
    samples = _integer(profile['samples'], 1, 'samples')
    points = _points(profile)
    started = perf_counter_ns()
    digest = file_hash(calibration / 'predictor.json')
    frozen = _prepare(profile, (p.U for p in points), calibration, digest)
    precomputation_ms = (perf_counter_ns() - started) / 1e6
    rows = []
    measured: dict[_Point, list[dict]] = {p: [] for p in points}
    for r, slot, point in _rotation(points, warmup + samples):
        row = _decision(frozen[point.U], point)
        if r >= warmup:
            measured[point].append(row)
        rows.append({'config_id': point.id, 'kind': 'warmup' if r < warmup else 'sample',
                     'sample_index': r if r < warmup else r - warmup, 'rotation_slot': slot, **row})

    configs = []
    for point in points:
        # Neither allocator reuse from a preceding configuration nor the timing
        # process's world/other populations should contribute to this measurement.
        with ProcessPoolExecutor(max_workers=1, mp_context=get_context('spawn')) as child:
            memory = child.submit(_memory, profile, calibration, digest, point).result()
        origin = frozen[point.U]
        if memory['snapshot_id'] != origin.snapshot_id:
            raise ValueError('RSS worker did not reconstruct the timed snapshot')
        configs.append({'config_id': point.id, **point._asdict(), 'snapshot_id': origin.snapshot_id,
                        'active_ues': sum(u.active is not None for u in origin.snapshot.terminals),
                        'phases_ms': {k: _statistics([row[k] for row in measured[point]]) for k in _PHASES},
                        'memory': memory})

    raw = 'scaling_samples.csv'
    write_start = perf_counter_ns()
    with (stage / raw).open('x', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    summary = {'policy_id': _POLICY, 'bootstrap_policy_id': _PREROLL, 'profile': profile,
               'calibration_hash': digest, 'samples_file': raw, 'configs': configs,
               'method': 'Periodic post-settlement snapshot; fresh planner without a prior tail. Compute-only '
                         'monotonic wall ms, from forecast through allocation of the first event-free segment; '
                         'no simulated signaling, input preparation, trace I/O, or queue delivery bookkeeping.',
               'rss_method': 'Separate spawned Linux process per configuration, one decision. After loading its '
                             'snapshot and selector, reset VmHWM, read VmRSS baseline and decision VmHWM peak '
                             '(KiB = 1024 bytes, includes resident shared pages).',
               'precomputation_ms': precomputation_ms, 'sample_file_write_ms': (perf_counter_ns() - write_start) / 1e6}
    write_json(stage / 'scaling.json', summary)
    return summary
