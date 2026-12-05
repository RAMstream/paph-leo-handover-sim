"""Restricted joint planning over paths with shared radio and feeder budgets."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from time import perf_counter
from typing import TYPE_CHECKING

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, OptimizeResult, milp
from scipy.sparse import csc_array

from paph.execution.handover import time_reached
from paph.planning.paths import CandidatePath, PathSegment, generate_paths

if TYPE_CHECKING:
    from paph.config import SelectorConfig
    from paph.simulation.types import DecisionSnapshot, ForecastView, TerminalView


_LEX_SLACK = 1e-7
_CAPACITY_TOL = 1e-12
_OBJECTIVE_TOL = 1e-9
_INTEGER_TOL = 1e-6


@dataclass(slots=True)
class JointPlan:
    chosen: dict[str, CandidatePath]
    candidates: dict[str, list[CandidatePath]]
    diagnostics: dict[str, object]
    timing_ms: dict[str, float]


@dataclass(frozen=True, slots=True)
class _EventGrid:
    forecast_rows: list[int]
    spans: dict[tuple[float, float], range]

    @classmethod
    def build(cls, snapshot: DecisionSnapshot, forecast: ForecastView,
              paths: list[CandidatePath]) -> _EventGrid:
        stop = forecast.start_tick + forecast.horizon_steps * forecast.step_ticks
        times = forecast.geometry.times_s
        start_s, end_s = times[snapshot.tick], times[stop]
        boundaries: dict[float, int | None] = {
            float(times[tick]): tick - forecast.start_tick
            for tick in range(snapshot.tick, stop + 1)
        }
        # Many columns share the same physical intervals; resolve their edges once.
        spans = {(s.start_s, s.end_s) for path in paths for s in path.segments}
        for start, end in spans:
            if start_s < start < end_s:
                boundaries.setdefault(start, None)
            if start_s < end < end_s:
                boundaries.setdefault(end, None)
        edges: list[float] = []
        rows: list[int] = []
        row = snapshot.tick - forecast.start_tick
        for edge, microstep in sorted(boundaries.items()):
            if microstep is not None:
                row = microstep
            if edges and time_reached(edges[-1], edge):
                # Use the physical clock when a confirmation and a microstep coincide.
                if microstep is not None:
                    edges[-1], rows[-1] = edge, row
            else:
                edges.append(edge)
                rows.append(row)

        def index(time_s: float) -> int:
            i = bisect_left(edges, time_s)
            if i and time_reached(edges[i - 1], time_s):
                return i - 1
            return min(i, len(edges) - 1)

        return cls(rows, {(a, b): range(index(a), index(b)) for a, b in spans})


def _resource_rows(paths: list[CandidatePath], forecast: ForecastView, grid: _EventGrid,
                   width: int, risk: bool) -> tuple[csc_array, np.ndarray]:
    load = forecast.budget_load if risk and forecast.budget_load is not None else forecast.load
    geom = forecast.geometry
    # Row numbers are assigned on first use, in segment/interval/radio/feeder
    # order. Separate maps per interval avoid constructing keys for each entry.
    resources = [(offset, {}, {}) for offset in grid.forecast_rows]
    limits: list[float] = []
    values: list[float] = []
    rows: list[int] = []
    indptr = [0]

    # The same segment duration multiplies usage and budget, so per-second rows
    # are equivalent to rows in airtime seconds and bits, without tiny durations.
    gw_scale = {gateway: max(1.0, float(forecast.gateway_bps[i]))
                for i, gateway in enumerate(geom.gateway_ids)}
    gw_limits = {gateway: float(forecast.gateway_bps[i]) / gw_scale[gateway]
                 for i, gateway in enumerate(geom.gateway_ids)}
    for path in paths:
        for segment in path.segments:
            if not segment.airtime and not segment.gateway_bps:
                continue
            for interval in grid.spans[segment.start_s, segment.end_s]:
                offset, radio, feeder = resources[interval]
                for sat, value in segment.airtime.items():
                    if value:
                        row = radio.get(sat)
                        if row is None:
                            row = radio[sat] = len(limits)
                            limits.append(max(0.0, 1.0 - float(load[offset, geom.sat_index[sat]])))
                        rows.append(row)
                        values.append(value)
                for gw, value in segment.gateway_bps.items():
                    if value:
                        row = feeder.get(gw)
                        if row is None:
                            row = feeder[gw] = len(limits)
                            limits.append(gw_limits[gw])
                        rows.append(row)
                        values.append(value / gw_scale[gw])
        indptr.append(len(rows))
    indptr.extend([len(rows)] * (width - len(paths)))  # optional empty eta column
    capacity = csc_array((values, rows, indptr), shape=(len(limits), width))
    capacity.sum_duplicates()  # canonical row order; overlapping segments add within a column
    return capacity, np.asarray(limits)


def _sample_violation(chosen: dict[str, CandidatePath], forecast: ForecastView,
                      grid: _EventGrid) -> float | None:
    sample_load, sample_rate = forecast.sample_load, forecast.sample_rate_bps
    if sample_load is None or sample_rate is None:
        return None
    geom = forecast.geometry
    requests: dict[tuple[int, int], dict[int, float]] = defaultdict(lambda: defaultdict(float))
    fixed_airtime: dict[tuple[int, int], float] = defaultdict(float)
    for path in chosen.values():
        for segment in path.segments:
            radio = [(geom.site_index[site], geom.sat_index[sat], bps)
                     for site, sat, bps in segment.radio_requests if bps]
            radio_sats = {sat for _, sat, _ in radio}
            fixed = [(sat, value) for identity, value in segment.airtime.items()
                     if value for sat in (geom.sat_index[identity],) if sat not in radio_sats]
            for interval in grid.spans[segment.start_s, segment.end_s]:
                for site, sat, bps in radio:
                    requests[interval, sat][site] += bps
                for sat, value in fixed:
                    fixed_airtime[interval, sat] += value

    # Feeder capacities and physical feeder availability are shared across samples.
    # Gateway rows have already been verified; only radio usage/budgets vary here.
    failed = np.zeros(sample_load.shape[0], dtype=bool)
    scratch = np.empty(failed.shape)
    usage = np.empty(failed.shape)
    for interval, sat in requests.keys() | fixed_airtime.keys():
        offset = grid.forecast_rows[interval]
        usage.fill(fixed_airtime.get((interval, sat), 0.0))
        for site, bps in requests.get((interval, sat), {}).items():
            rates = sample_rate[:, offset, site, sat]
            scratch.fill(np.inf)
            np.divide(bps, rates, out=scratch, where=rates > 0.0)
            usage += scratch
        failed |= usage > np.maximum(0.0, 1.0 - sample_load[:, offset, sat]) + _CAPACITY_TOL
        if failed.all():
            return 1.0
    return float(failed.mean())


def _incumbent(result: OptimizeResult, owners: np.ndarray, user_count: int, width: int,
               capacity: csc_array, limits: np.ndarray, critical: np.ndarray, critical_floor: float,
               satisfaction: np.ndarray, has_eta: bool, fairness_floor: float
               ) -> tuple[np.ndarray, float, float] | None:
    if result.x is None:
        return None
    x = np.asarray(result.x)
    if x.shape != (width,) or not np.isfinite(x).all():
        return None
    z = x[:len(owners)]
    integer = z >= 0.5
    if np.any(np.abs(z - integer) > _INTEGER_TOL):
        return None
    selected = np.flatnonzero(integer)
    if not np.array_equal(owners[selected], np.arange(user_count)):
        return None
    k = float(critical[selected].sum())
    if k < critical_floor - _OBJECTIVE_TOL:
        return None
    eta = 0.0
    if has_eta:
        q = satisfaction[selected]
        eta = float(q[~np.isnan(q)].min())
        if not max(0.0, fairness_floor) - _OBJECTIVE_TOL <= x[-1] <= min(1.0, eta) + _OBJECTIVE_TOL:
            return None
    exact = np.zeros(width)
    exact[selected] = 1.0
    if np.any(capacity @ exact > limits + _CAPACITY_TOL):
        return None
    return selected, k, eta


def _fallback(users: list[TerminalView], offsets: list[int], paths: list[CandidatePath],
              capacity: csc_array, limits: np.ndarray, decision_index: int) -> np.ndarray:
    remaining = limits.copy()
    selected = np.empty(len(users), dtype=int)
    priority = sorted(range(len(users)), key=lambda u: (-users[u].critical_debt,
                                                        (u - decision_index) % len(users)))
    for user in priority:
        indices = range(offsets[user], offsets[user + 1])
        holds = []
        critical = []
        detach = None
        for i in indices:
            p = paths[i]
            if p.proposal.action == 'hold':
                holds.append(i)
            elif p.proposal.action == 'connect' and p.proposal.requested_rate_bps <= users[user].critical_bps:
                critical.append(i)
            elif p.proposal.action == 'detach' and all(link is None for link in p.sequence):
                detach = i
        order = lambda i: (paths[i].cost, i)
        for i in (*sorted(holds, key=order), *sorted(critical, key=order), detach):
            if i is None:
                raise ValueError(f'missing all-detach path for {users[user].id}')
            start, end = capacity.indptr[i:i + 2]
            rows, use = capacity.indices[start:end], capacity.data[start:end]
            left = remaining[rows] - use
            if (left >= -_CAPACITY_TOL).all():
                remaining[rows] = left
                selected[user] = i
                break
        else:
            raise ValueError(f'all-detach path consumes resources for {users[user].id}')
    return selected


def solve_columns(snapshot: DecisionSnapshot, forecast: ForecastView, cfg: SelectorConfig,
                  candidates: dict[str, list[CandidatePath]], *, risk: bool = True,
                  deadline: float | None = None) -> JointPlan:
    """Solve the given finite column set, independently of candidate generation."""
    started = perf_counter()
    users = sorted(snapshot.terminals, key=lambda user: user.id)
    paths: list[CandidatePath] = []
    offsets = [0]
    for user in users:
        paths.extend(candidates[user.id])
        offsets.append(len(paths))
    n = len(paths)
    owners = np.repeat(np.arange(len(users)), np.diff(offsets))
    critical = np.fromiter((p.critical_fraction for p in paths), dtype=float, count=n)
    satisfaction = np.fromiter((np.nan if p.satisfaction is None else p.satisfaction for p in paths),
                               dtype=float, count=n)
    fairness = cfg.planning.fairness_enabled
    demand_cols = np.flatnonzero(~np.isnan(satisfaction)) if fairness else np.empty(0, dtype=int)
    has_eta = bool(demand_cols.size)
    width = n + has_eta
    cost = np.fromiter((0.05 * p.cost - (1.0 + (users[u].service_debt if fairness else 0.0))
                       * p.normal_fraction for p, u in zip(paths, owners, strict=True)), dtype=float, count=n)
    grid = _EventGrid.build(snapshot, forecast, paths)
    capacity, limits = _resource_rows(paths, forecast, grid, width, risk)

    group = csc_array((np.ones(n), (owners, np.arange(n))), shape=(len(users), width))
    constraints = [LinearConstraint(group, 1.0, 1.0)]
    if limits.size:
        constraints.append(LinearConstraint(capacity, -np.inf, limits))
    if has_eta:
        q_users, inverse = np.unique(owners[demand_cols], return_inverse=True)
        q_data = np.concatenate((-satisfaction[demand_cols], np.ones(q_users.size)))
        q_rows = np.concatenate((inverse, np.arange(q_users.size)))
        q_cols = np.concatenate((demand_cols, np.full(q_users.size, n)))
        q_matrix = csc_array((q_data, (q_rows, q_cols)), shape=(q_users.size, width))
        constraints.append(LinearConstraint(q_matrix, -np.inf, 0.0))

    bounds = Bounds(0.0, 1.0)
    integrality = np.ones(width, dtype=np.uint8)
    if has_eta:
        integrality[-1] = 0
    interactive = cfg.planning.budget_mode == 'interactive'
    if interactive and deadline is None:
        deadline = started + 1.0
    stages: list[dict[str, object]] = []
    timing: dict[str, float] = {}
    best: tuple[np.ndarray, float, float] | None = None
    critical_floor = fairness_floor = -np.inf
    completed = True

    def shelf(weights: np.ndarray, floor: float) -> LinearConstraint:
        return LinearConstraint(csc_array(weights[None, :]), floor, np.inf)

    for level in ('critical', 'fairness', 'service'):
        objective = np.zeros(width)
        if level == 'critical':
            objective[:n] = -critical
        elif level == 'fairness':
            if not has_eta:
                continue
            objective[-1] = -1.0
        else:
            objective[:n] = cost

        options: dict[str, float | int] = {'mip_rel_gap': 0.0}
        stage_start = perf_counter()
        if interactive:
            remaining = deadline - stage_start
            if remaining <= 0.0:
                completed = False
                break
            options['time_limit'] = remaining
        else:
            options['node_limit'] = 256
        result = milp(objective, integrality=integrality, bounds=bounds, constraints=constraints, options=options)
        timing[f'milp_{level}_ms'] = (perf_counter() - stage_start) * 1e3
        incumbent = _incumbent(result, owners, len(users), width, capacity, limits, critical,
                               critical_floor, satisfaction, has_eta, fairness_floor)

        record: dict[str, object] = {
            'level': level, 'status': int(result.status),
            'gap': _finite_float(result.get('mip_gap')), 'nodes': _node_count(result.get('mip_node_count')),
            'objective': None, 'incumbent_verified': incumbent is not None,
        }
        stages.append(record)
        if incumbent is None:
            completed = False
            break

        def score(solution: tuple[np.ndarray, float, float]) -> float:
            selected, k, eta = solution
            if level == 'critical':
                return -k
            if level == 'fairness':
                return -eta
            return float(cost[selected].sum())

        value = score(incumbent)
        record['objective'] = value if level == 'service' else -value
        # An interrupted solver can return a worse candidate than the verified
        # previous-stage solution, which is also feasible for this stage.
        if best is None or value <= score(best):
            best = incumbent
        completed &= result.status == 0 and value <= score(best) + _OBJECTIVE_TOL

        if level == 'critical':
            critical_floor = best[1] - _LEX_SLACK
            constraints.append(shelf(-objective, critical_floor))
        elif level == 'fairness':
            fairness_floor = best[2] - _LEX_SLACK
            constraints.append(shelf(-objective, fairness_floor))

    fallback_used = best is None
    selected = (_fallback(users, offsets, paths, capacity, limits, snapshot.decision_index)
                if best is None else best[0])
    chosen = {user.id: paths[i] for user, i in zip(users, selected, strict=True)}
    diagnostics = {
        'stages': stages,
        'fallback_used': fallback_used,
        'restricted_lexicographic_optimal': completed and not fallback_used and len(stages) == 3,
        'interactive_time_limited': interactive,
        'predicted_joint_capacity_violation_rate': _sample_violation(chosen, forecast, grid) if risk else None,
    }
    timing['solve_ms'] = (perf_counter() - started) * 1e3
    return JointPlan(chosen, candidates, diagnostics, timing)


def _finite_float(value: float | None) -> float | None:
    return float(value) if value is not None and np.isfinite(value) else None


def _node_count(value: float | None) -> int | None:
    return int(value) if value is not None and np.isfinite(value) else None


class CoordinatedPlanner:
    def __init__(self, cfg: SelectorConfig, *, risk: bool = True) -> None:
        self.cfg = cfg
        self.risk = risk
        self._previous: dict[str, CandidatePath] = {}

    def solve(self, snapshot: DecisionSnapshot, forecast: ForecastView) -> JointPlan:
        started = perf_counter()
        candidates = generate_paths(snapshot, forecast, self.cfg, risk=self.risk, previous=self._previous)
        path_ms = (perf_counter() - started) * 1e3
        deadline = started + 1.0 if self.cfg.planning.budget_mode == 'interactive' else None
        plan = solve_columns(snapshot, forecast, self.cfg, candidates, risk=self.risk, deadline=deadline)
        plan.timing_ms['path_generation_ms'] = path_ms
        self._previous = plan.chosen
        return plan
