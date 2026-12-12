"""Finite path columns and the shared layered association dynamic program."""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from itertools import chain
from typing import Literal

import numpy as np

from paph.config import SelectorConfig
from paph.execution.handover import next_boundary, time_reached
from paph.simulation.types import DecisionSnapshot, ForecastView, Link, Proposal, QueueBatch, TerminalView


@dataclass(frozen=True, slots=True)
class PathSegment:
    start_s: float
    end_s: float
    airtime: Mapping[str, float]
    gateway_bps: Mapping[str, float]
    radio_requests: tuple[tuple[str, str, float], ...]
    critical_bits: float = 0.0
    normal_bits: float = 0.0
    delay_ms: float | None = None


_Action = Literal['hold', 'connect', 'detach']


@dataclass(frozen=True, slots=True, eq=False)
class CandidatePath:
    proposal: Proposal
    sequence: tuple[Link | None, ...]
    segments: tuple[PathSegment, ...]
    critical_fraction: float
    normal_fraction: float
    satisfaction: float | None
    cost: float
    failure_mask: np.ndarray
    start_tick: int = -1
    step_ticks: int = 0
    actions: tuple[_Action, ...] = ()
    switch_count: int = 0


def compute_ahp_weights(pairwise_matrix: Sequence[Sequence[float]]) -> tuple[np.ndarray, float]:
    matrix = np.asarray(pairwise_matrix, dtype=float)
    eigenvalues, eigenvectors = np.linalg.eig(matrix)
    leading = int(np.argmax(eigenvalues.real))
    weights = np.abs(eigenvectors[:, leading].real)
    weights /= weights.sum()
    n = len(matrix)
    random_index = {3: 0.58, 4: 0.90, 5: 1.12}.get(n, 1.12)
    consistency = (float(eigenvalues[leading].real) - n) / ((n - 1) * random_index) if n > 2 else 0.0
    return weights, consistency


def rank_backups(primary: CandidatePath, alternatives: Iterable[CandidatePath]) -> tuple[Link, ...]:
    if primary.proposal.target is None:
        return ()
    """Rank first links by availability in the same draws in which the primary fails."""
    failed = primary.failure_mask
    conditional = bool(failed.any())
    scores: dict[Link, tuple[float, float]] = {}
    for alternate in alternatives:
        target = alternate.proposal.target
        if target is None or target == primary.proposal.target:
            continue
        mask = alternate.failure_mask
        relevant = mask[failed] if conditional else mask
        score = (float(relevant.mean()) if relevant.size else 0.0, alternate.cost)
        if target not in scores or score < scores[target]:
            scores[target] = score
    return tuple(sorted(scores, key=lambda link: (*scores[link], link)))


class _Hold(Enum):
    KEEP = 'hold'


_KEEP = _Hold.KEEP
_Choice = Link | None | _Hold
_Order = tuple[int, str, str]


def _link_order(link: Link | None) -> _Order:
    return (1, '', '') if link is None else (0, link.sat_id, link.gateway_id)


@dataclass(frozen=True, slots=True)
class _State:
    active: Link | None = None
    pending: Link | None = None
    origin: Link | None = None
    confirm: float | None = None
    dwell: float = 0.0
    hit: float = 0.0

    @classmethod
    def from_terminal(cls, terminal: TerminalView) -> _State:
        return cls(terminal.active, terminal.pending, terminal.pending_origin, terminal.confirm_at_s,
                   terminal.dwell_until_s, terminal.interrupted_until_s)


@dataclass(frozen=True, slots=True)
class _Slice:
    row: int
    start: float
    end: float
    active: Link | None
    serving: Link | None
    pending: Link | None


@dataclass(slots=True, eq=False)
class _SteadyTail:
    """Remainder of a layer with no pending confirmation or interruption."""
    active: Link | None
    slices: tuple[_Slice, ...]
    terms: dict[float, tuple[float, ...]]


@dataclass(frozen=True, slots=True, eq=False)
class _Arc:
    end: _State
    prefix: tuple[_Slice, ...]
    switches: int
    tail: _SteadyTail | None = None

    def parts(self) -> Iterable[_Slice]:
        return self.prefix if self.tail is None else chain(self.prefix, self.tail.slices)


class _Program:
    __slots__ = ('cost', 'order', 'choices')

    def __init__(self, cost: float = 0.0, order: tuple[_Order, ...] = (), choices: tuple[_Choice, ...] = ()):
        self.cost, self.order, self.choices = cost, order, choices

    def prepend(self, choice: _Choice, link: Link | None, cost: float) -> _Program:
        return _Program(cost + self.cost, (_link_order(link), *self.order), (choice, *self.choices))

    def __lt__(self, other: _Program) -> bool:
        if abs(self.cost - other.cost) > 1e-12:
            return self.cost < other.cost
        return self.order < other.order

_Commitment = dict[tuple[int, int], float]
_OwnCommitments = tuple[_Commitment, _Commitment]
_FixedBudgets = tuple[np.ndarray, np.ndarray, _OwnCommitments]
_NORMAL_DEADLINE_S = 2.0


class _Window:
    def __init__(self, snapshot: DecisionSnapshot, forecast: ForecastView, cfg: SelectorConfig,
                 *, risk: bool, conservative: bool):
        self.snapshot, self.cfg = snapshot, cfg
        self.geometry = forecast.geometry
        self.step = forecast.step_ticks
        offset = snapshot.tick - forecast.start_tick
        self.horizon = min(forecast.horizon_steps, (len(forecast.load) - offset) // self.step)
        self.rows = self.horizon * self.step
        if offset < 0 or self.rows <= 0:
            raise ValueError('Forecast does not cover a planning layer at the decision tick')
        rows = slice(offset, offset + self.rows)
        self.times = self.geometry.times_s[snapshot.tick:snapshot.tick + self.rows + 1]
        self.duration = float(self.times[-1] - self.times[0])
        # Normal traffic can split a critical-only booking at an expiry inside a
        # microstep. Check future arrivals once, then check existing batches per UE.
        self.edges = frozenset(self.times.tolist())
        self.normal_expiries_aligned = all(
            t + _NORMAL_DEADLINE_S >= self.times[-1] or t + _NORMAL_DEADLINE_S in self.edges
            for t in self.edges
        )
        self.point_load, self.point_rate = forecast.load[rows], forecast.rate_bps[rows]
        self.load = forecast.budget_load[rows] if conservative and forecast.budget_load is not None else self.point_load
        self.rate = (forecast.budget_rate_bps[rows] if conservative and forecast.budget_rate_bps is not None
                     else self.point_rate)
        self.feeder = forecast.feeder_up[rows]
        self.gateway = forecast.gateway_bps
        self.sample_load = forecast.sample_load[:, rows] if risk and forecast.sample_load is not None else None
        self.sample_rate = forecast.sample_rate_bps[:, rows] if risk and forecast.sample_rate_bps is not None else None
        samples = self.sample_load if self.sample_load is not None else self.sample_rate
        self.samples = len(samples) if samples is not None else 0
        self.no_failures = np.zeros(1 + self.samples, dtype=bool)
        self.no_capacity = np.zeros(1 + self.samples)
        self.no_failures.flags.writeable = self.no_capacity.flags.writeable = False
        self.weights, self.ahp_cr = compute_ahp_weights(cfg.planning.ahp_pairwise)
        self.sat_links = tuple(tuple(Link(sat, gateway) for gateway in self.geometry.gateway_ids)
                               for sat in self.geometry.sat_ids)
        self.link_indices = {link: (i, j) for i, links in enumerate(self.sat_links) for j, link in enumerate(links)}
        self.normal_caps = {ue.id: 2 * ue.traffic_profile.normal_bps for ue in cfg.terminals}

    def committed(self) -> tuple[np.ndarray, np.ndarray, dict[str, _OwnCommitments]]:
        """Project fixed commitments without other terminals' tentative migrations.

        The peak floor inside a microstep is retained until its next sample, including
        both old and pending floors when confirmation falls strictly inside that step.
        """
        shape_air, shape_gw = self.point_load.shape, (self.rows, len(self.gateway))
        total_air, total_gw = np.zeros(shape_air), np.zeros(shape_gw)
        own: dict[str, _OwnCommitments] = {}
        graphs: dict[str, _LinkModel] = {}
        idle: _OwnCommitments = {}, {}
        for ue in sorted(self.snapshot.terminals, key=lambda terminal: terminal.id):
            if ue.active is None and ue.pending is None:
                own[ue.id] = idle
                continue
            if ue.site_id not in graphs:
                graphs[ue.site_id] = _LinkModel(self, ue.site_id, 0.0)
            graph = graphs[ue.site_id]
            air: _Commitment = {}
            gw: _Commitment = {}
            state = _State.from_terminal(ue)
            for level in range(self.horizon):
                arc = graph.arc(level, state, _KEEP)
                state = arc.end
                for part in arc.parts():
                    reservations: dict[int, float] = {}
                    for link in (part.active, part.pending):
                        if link is None:
                            continue
                        sat, gateway = self.link_indices[link]
                        duplicate = link == part.pending and part.active is not None and link.sat_id == part.active.sat_id
                        if not duplicate:
                            rate = self.point_rate[part.row, graph.site, sat]
                            key = part.row, sat
                            air[key] = max(air.get(key, 0.0), ue.critical_bps / rate)
                        reservations[gateway] = reservations.get(gateway, 0.0) + ue.critical_bps
                    for gateway, rate in reservations.items():
                        key = part.row, gateway
                        gw[key] = max(gw.get(key, 0.0), rate)
            own[ue.id] = air, gw
            for key, rate in air.items():
                total_air[key] += rate
            for key, rate in gw.items():
                total_gw[key] += rate
        return total_air, total_gw, own


_UNCONSTRAINED = object()


@dataclass(slots=True, eq=False)
class _Profile:
    capacity: np.ndarray
    min_capacity: float
    airtime_pool: float
    serving_rate: float
    reserve_air: float
    reserve_bps: float
    reservation_utilization: float
    reservation_failed: np.ndarray
    delay: float


class _LinkModel:
    """Physical transitions and prices for one site, critical floor and set of commitments."""

    def __init__(self, window: _Window, site_id: str, critical: float, *, margins: bool = False,
                 fixed: _FixedBudgets | None = None):
        self.w, self.site_id = window, site_id
        self.site = window.geometry.site_index[site_id]
        self.critical, self.fixed = critical, fixed
        self.margins = margins
        self._profiles: dict[tuple, _Profile] = {}
        self._arcs: dict[tuple, _Arc] = {}
        self._steps: dict[tuple[int, _State], _Arc] = {}
        self.programs: dict[tuple[frozenset[Link], ...], dict[tuple, _Program]] = {}
        self._tails: dict[tuple[int, Link | None], _SteadyTail] = {}
        self._scores: dict[tuple, float] = {}
        self._local_cost: dict[tuple, float] = {}
        self.critical_rollouts: dict[tuple, tuple] = {}
        self._radio: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}
        self._outlets: dict[tuple[int, int], tuple[Link, ...]] = {}

    def _row(self, level: int) -> int:
        return level * self.w.step

    def _physical(self, row: int, link: Link) -> bool:
        sat, gateway = self.w.link_indices[link]
        return bool(self.w.point_rate[row, self.site, sat] > 0 and self.w.feeder[row, sat, gateway])

    def _has_resource(self, row: int, link: Link, *, point: bool) -> bool:
        sat, gateway = self.w.link_indices[link]
        rate = self.w.point_rate if point else self.w.rate
        load = self.w.point_load if point else self.w.load
        return bool(rate[row, self.site, sat] > 0 and load[row, sat] < 1 and self.w.gateway[gateway] > 0)

    def _usable(self, row: int, link: Link) -> bool:
        return self._physical(row, link) and self._has_resource(row, link, point=False)

    @staticmethod
    def _link(state: _State, choice: _Choice) -> Link | None:
        return state.pending or state.active if choice is _KEEP else choice

    def _settle(self, row: int, now: float, state: _State) -> tuple[_State, int]:
        active, pending = state.active, state.pending
        if active is not None and not self._physical(row, active):
            state = replace(state, active=None)
        if pending is not None:
            if not self._physical(row, pending) or not self._has_resource(row, pending, point=True):
                state = replace(state, pending=None, confirm=None, origin=None)
            elif state.confirm is not None and time_reached(now, state.confirm):
                execution = self.w.cfg.execution
                hit = max(state.hit, now + execution.mbb_hit_s) if execution.mode == 'mbb' else state.hit
                switched = int(state.origin is not None and state.origin != pending)
                return _State(pending, dwell=now + execution.dwell_s, hit=hit), switched
        if state.dwell and (state.active is None or time_reached(now, state.dwell)):
            state = replace(state, dwell=0.0)
        if state.hit and time_reached(now, state.hit):
            state = replace(state, hit=0.0)
        return state, 0

    def _begin(self, now: float, state: _State, choice: _Choice) -> _State:
        if choice is _KEEP or (choice is not None and choice == state.pending):
            return state
        if choice is None:
            return _State(hit=state.hit)
        if choice == state.active:
            return replace(state, pending=None, origin=None, confirm=None)
        execution = self.w.cfg.execution
        active, hit = state.active, state.hit
        if execution.mode == 'bbm' and active is not None:
            active, hit = None, max(hit, now + execution.bbm_hit_s)
        return _State(active, choice, state.active or state.origin, now + execution.confirm_delay_s, state.dwell, hit)

    def arc(self, level: int, state: _State, choice: _Choice) -> _Arc:
        key = level, state, choice
        cached = self._arcs.get(key)
        if cached is not None:
            return cached
        start = self._row(level)
        now = float(self.w.times[start])
        state, switches = self._settle(start, now, state)
        state = self._begin(now, state, choice)
        pieces = []
        stop = start + self.w.step
        tail = None
        for row in range(start, stop):
            # Once the preparation and interruption have ended, dwell still
            # constrains the next decision, but cannot change service in this layer.
            if state.pending is None and not state.hit:
                tail = self._steady_tail(row, stop, state.active)
                if tail.slices:
                    dwell = state.dwell
                    if dwell and (tail.active is None or time_reached(tail.slices[-1].start, dwell)):
                        dwell = 0.0
                    if state.active != tail.active or dwell != state.dwell:
                        state = replace(state, active=tail.active, dwell=dwell)
                break
            step_key = row, state
            step = self._steps.get(step_key)
            if step is None:
                step = self._steps[step_key] = self._advance(row, state)
            pieces.extend(step.prefix)
            state = step.end
            switches += step.switches
        result = _Arc(state, tuple(pieces), switches, tail)
        self._arcs[key] = result
        return result

    def _steady_tail(self, row: int, stop: int, active: Link | None) -> _SteadyTail:
        key = row, active
        tail = self._tails.get(key)
        if tail is None:
            pieces = []
            for tick in range(row, stop):
                now, end = float(self.w.times[tick]), float(self.w.times[tick + 1])
                if time_reached(now, end):
                    continue
                if active is not None and not self._physical(tick, active):
                    active = None
                pieces.append(_Slice(tick, now, end, active, active, None))
            tail = self._tails[key] = _SteadyTail(active, tuple(pieces), {})
        return tail

    def _advance(self, row: int, state: _State) -> _Arc:
        now, end = float(self.w.times[row]), float(self.w.times[row + 1])
        pieces, switches = [], 0
        while not time_reached(now, end):
            state, switched = self._settle(row, now, state)
            switches += switched
            boundary = next_boundary(now, end, (state.confirm, state.hit))
            service = state.active if time_reached(now, state.hit) else None
            pieces.append(_Slice(row, now, boundary, state.active, service, state.pending))
            now = boundary
        return _Arc(state, tuple(pieces), switches)

    def _resource(self, row: int, sat: int, gateway: int) -> tuple[np.ndarray, np.ndarray, float]:
        w = self.w
        key = row, sat
        radio = self._radio.get(key)
        if radio is None:
            n = 1 + w.samples
            rate, air = np.empty(n), np.empty(n)
            rate[0], air[0] = w.rate[row, self.site, sat], 1 - w.load[row, sat]
            rate[1:] = w.sample_rate[:, row, self.site, sat] if w.sample_rate is not None else w.point_rate[row, self.site, sat]
            air[1:] = 1 - (w.sample_load[:, row, sat] if w.sample_load is not None else w.point_load[row, sat])
            if self.fixed is not None:
                total_air, _, (own_air, _) = self.fixed
                air -= total_air[key] - own_air.get(key, 0.0)
            np.maximum(air, 0, out=air)
            radio = self._radio[key] = rate, air
        gw = float(w.gateway[gateway])
        if self.fixed is not None:
            _, total_gw, (_, own_gw) = self.fixed
            gw_key = row, gateway
            gw -= total_gw[gw_key] - own_gw.get(gw_key, 0.0)
        return radio[0], radio[1], max(gw, 0.0)

    def profile(self, part: _Slice) -> _Profile:
        same_access = (part.active is not None and part.pending is not None
                       and part.active.sat_id == part.pending.sat_id)
        w, row = self.w, part.row
        book_overlap = w.cfg.planning.model_mbb_overlap or w.cfg.execution.mode == 'bbm' or part.active is None
        key = row, part.serving, part.pending, same_access, book_overlap
        cached = self._profiles.get(key)
        if cached is not None:
            return cached
        n = 1 + w.samples
        reserve_air = reserve_bps = reserve_utilization = delay = service_rate = pool = 0.0
        failed = w.no_failures
        pending = part.pending

        if pending is not None and self.critical > 0:
            sat, gateway = w.link_indices[pending]
            rate, air, gw = self._resource(row, sat, gateway)
            # Keep a positive commitment above any feasible unit airtime budget if
            # the conservative rate is zero; only cancellation removes the promise.
            target_air = np.divide(self.critical, rate, out=np.full(n, np.inf), where=rate > 0)
            failed = (rate <= 0) | (self.critical > gw + 1e-10)
            if not same_access:
                failed |= target_air > air + 1e-12
            if book_overlap:
                if not same_access:
                    reserve_air = float(target_air[0]) if rate[0] > 0 else 2.0
                    reserve_utilization = min(1.0, reserve_air / air[0]) if air[0] > 0 else 1.0
                reserve_bps = self.critical
        if part.serving is not None:
            sat, gateway = w.link_indices[part.serving]
            rate, air, gw = self._resource(row, sat, gateway)
            pool, service_rate = float(air[0]), float(rate[0])
            if reserve_bps and pending.gateway_id == part.serving.gateway_id:
                gw = max(0.0, gw - reserve_bps)
            capacity = np.minimum(air * rate, gw)
            tick = w.snapshot.tick + row
            delay = float(w.geometry.user_delay_ms[tick, self.site, sat] + w.geometry.feeder_delay_ms[tick, sat, gateway])
            min_capacity = float(capacity.min())
        else:
            capacity, min_capacity = w.no_capacity, 0.0
        profile = _Profile(capacity, min_capacity, pool, service_rate, reserve_air, reserve_bps,
                           reserve_utilization, failed, delay)
        self._profiles[key] = profile
        return profile

    def _metric(self, part: _Slice, requested: float) -> float:
        if part.serving is None:
            return 1.0
        key = part.row, part.serving, part.pending, requested
        value = self._local_cost.get(key)
        if value is None:
            profile = self.profile(part)
            capacity = profile.capacity
            if capacity[0] <= 0:
                value = 1.0
            else:
                delay = min(profile.delay / 90.0, 1.0)
                utilization = min(requested, float(capacity[0])) / (profile.serving_rate * profile.airtime_pool)
                if profile.min_capacity >= requested and part.pending is None:
                    risk = 0.0
                else:
                    failed = profile.reservation_failed[1:] | (capacity[1:] + 1e-10 < requested)
                    risk = np.count_nonzero(failed) / failed.size if failed.size else 0.0
                if self.margins:
                    # A soft charge for low remaining headroom, not a probability guarantee.
                    risk = max(risk, max(0.0, (requested - float(capacity[0])) / max(requested, 1.0)))
                alpha, _, gamma, delta = self.w.weights
                value = float(alpha * delay + gamma * min(utilization, 1.0) + delta * risk)
            self._local_cost[key] = value
        return value

    def _outgoing(self, row: int, sat: int) -> tuple[Link, ...]:
        key = row, sat
        if key not in self._outlets:
            self._outlets[key] = tuple(link for link in self.w.sat_links[sat] if self._usable(row, link))
        return self._outlets[key]

    def score(self, arc: _Arc, requested: float) -> float:
        key = arc, requested
        cached = self._scores.get(key)
        if cached is None:
            terms = (self._metric(part, requested) * (part.end - part.start) for part in arc.prefix)
            tail = arc.tail
            if tail is not None:
                values = tail.terms.get(requested)
                if values is None:
                    values = tail.terms[requested] = tuple(
                        self._metric(part, requested) * (part.end - part.start) for part in tail.slices)
                # Keep the original built-in sum and its term order, not a
                # separately rounded subtotal for the shared suffix.
                terms = chain(terms, values)
            service = sum(terms)
            cached = self._scores[key] = service / self.w.duration + self.w.weights[1] * arc.switches / self.w.horizon
        return cached


class _GraphPool:
    """One decision. Different normal demands may use the same physical model, never another UE's budget."""

    def __init__(self, window: _Window, *, margins: bool = False,
                 commitments: tuple[np.ndarray, np.ndarray, dict[str, _OwnCommitments]] | None = None):
        self.window, self.margins, self.commitments = window, margins, commitments
        self.models: dict[tuple, _LinkModel] = {}
        self.graphs: dict[tuple[_LinkModel, float], _Graph] = {}

    def for_terminal(self, ue: TerminalView) -> _Graph:
        key = ue.site_id, ue.critical_bps
        fixed = None
        if self.commitments is not None:
            air, gateways, own = self.commitments
            own_air, own_gateways = own[ue.id]
            key += (tuple(own_air.items()), tuple(own_gateways.items()))
            fixed = air, gateways, own[ue.id]
        model = self.models.get(key)
        if model is None:
            model = self.models[key] = _LinkModel(self.window, ue.site_id, ue.critical_bps,
                                                 margins=self.margins, fixed=fixed)
        graph_key = model, ue.normal_bps
        graph = self.graphs.get(graph_key)
        if graph is None:
            graph = self.graphs[graph_key] = _Graph(model, ue.normal_bps)
        return graph


class _Graph:
    """Demand-specific candidate menu and FIFO bookings; profiles are owned by the link model."""

    def __init__(self, model: _LinkModel, normal: float):
        self.model, self.w, self.normal = model, model.w, normal
        self._top: dict[int, frozenset[Link]] = {}
        self._best: dict[tuple, _Program] | None = None
        self._fifo_projections: dict[tuple, tuple] = {}
        self._rollouts: dict[tuple, tuple] = {}

    def _layer_links(self, level: int) -> frozenset[Link]:
        if level not in self._top:
            m, w = self.model, self.w
            row = m._row(level)
            tick = w.snapshot.tick + row
            available = [(s, m._outgoing(row, int(s))) for s in np.flatnonzero(w.rate[row, m.site] > 0)]
            if m.margins:
                cautious = [(s, links) for s, links in available if links and w.load[row, s] < 0.9
                            and w.geometry.elevation_deg[tick, m.site, s] >= w.cfg.resources.min_elev_deg + 5.0
                            and w.geometry.rem_vis_s[tick, m.site, s] >= 15.0]
                available = cautious or available
            scores = []
            for sat, links in available:
                if links:
                    cost = min(m._metric(_Slice(row, 0, 0, link, link, None), m.critical + self.normal)
                               for link in links)
                    scores.append((cost, w.geometry.sat_ids[sat], links))
            scores.sort()
            self._top[level] = frozenset(link for _, _, links in scores[:w.cfg.candidate_limit] for link in links)
        return self._top[level]

    def options(self, level: int, settled: _State) -> tuple[_Choice, ...]:
        m = self.model
        row = m._row(level)
        now = float(self.w.times[row])
        links = set(self._layer_links(level))
        for retained in (settled.active, settled.pending):
            if retained is not None:
                links.update(m._outgoing(row, self.w.link_indices[retained][0]))
        held = settled.pending or settled.active
        if held is not None:
            links.discard(held)
        blocked = (settled.active is not None and not time_reached(now, settled.dwell)
                   and m._has_resource(row, settled.active, point=True))
        if blocked:
            links.intersection_update((settled.active,))
        return (*((_KEEP,) if held is not None else ()), *sorted(links), None)

    def best(self, level: int, state: _State, requested: float) -> _Program:
        if level == self.w.horizon:
            return _Program()
        m = self.model
        row = m._row(level)
        now = float(self.w.times[row])
        # State at an interval boundary is not settled here: the arc accounts for any
        # confirmation (and switch cost) exactly once, before applying the new action.
        if state.dwell and time_reached(now, state.dwell):
            state = replace(state, dwell=0.0)
        if state.hit and time_reached(now, state.hit):
            state = replace(state, hit=0.0)
        if self._best is None:
            # A different full-rate request can change which satellites make the cut,
            # even for the critical-only DP. Share only identical admissible menus.
            menu = tuple(self._layer_links(i) for i in range(self.w.horizon))
            table = m.programs.get(menu)
            if table is None:
                table = m.programs[menu] = {}
            self._best = table
        key = level, state, requested
        if key not in self._best:
            settled, _ = m._settle(row, now, state)
            self._best[key] = min(self.after(level, state, settled, choice, requested)
                                  for choice in self.options(level, settled))
        return self._best[key]

    def after(self, level: int, state: _State, settled: _State, choice: _Choice, requested: float) -> _Program:
        arc = self.model.arc(level, state, choice)
        return self.best(level + 1, arc.end, requested).prepend(
            choice, self.model._link(settled, choice), self.model.score(arc, requested))

    def checked_tail(self, state: _State, previous: CandidatePath, requested: float) -> tuple[_Choice, ...] | None:
        w = self.w
        elapsed = w.snapshot.tick - previous.start_tick
        if previous.step_ticks != w.step or elapsed <= 0 or elapsed % w.step:
            return None
        offset = elapsed // w.step
        suffix = previous.sequence[offset:offset + w.horizon]
        if not suffix:
            return None
        actions = previous.actions[offset:offset + w.horizon]
        choices = []
        for level, link in enumerate(suffix):
            row = self.model._row(level)
            now = float(w.times[row])
            settled, _ = self.model._settle(row, now, state)
            action = actions[level] if actions else 'detach' if link is None else 'connect'
            if action == 'hold':
                # A hold was bound to an absolute association, not just a relative slot.
                if link != (settled.pending or settled.active):
                    return None
                choice = _KEEP
            elif action == 'detach':
                choice = None
            elif link is not None and self.model._usable(row, link):
                active = settled.active
                protected = (active is not None and not time_reached(now, settled.dwell)
                             and self.model._has_resource(row, active, point=True))
                if protected and link not in (active, settled.pending):
                    return None
                choice = _KEEP if link == settled.pending or (link == active and settled.pending is None) else link
            else:
                return None
            choices.append(choice)
            state = self.model.arc(level, state, choice).end
        return (*choices, *self.best(len(choices), state, requested).choices)

    def column(self, terminal: TerminalView, state: _State, choices: tuple[_Choice, ...], requested: float) -> CandidatePath:
        w = self.w
        normal_cap = w.normal_caps.get(terminal.id, 2 * terminal.normal_bps)
        # After the menu has been chosen, a critical-only path never serves
        # ordinary bits. If no expiry splits a step, their volume cannot affect it.
        key = state, choices, requested, terminal.critical_queue
        if (requested == self.model.critical and w.normal_expiries_aligned
                and all(b.expires_s in w.edges or b.expires_s >= w.times[-1] for b in terminal.normal_queue)):
            cache = self.model.critical_rollouts
        else:
            cache = self._rollouts
            key += terminal.normal_queue, normal_cap
        if key not in cache:
            cache[key] = self._rollout(state, choices, requested, terminal.critical_queue,
                                       terminal.normal_queue, normal_cap)
        sequence, actions, segments, delivered_c, delivered_n, cost, failures, switches = cache[key]
        future = (w.rows - 1) * w.cfg.dt_sim
        demand_c = future * self.model.critical + sum(batch.bits for batch in terminal.critical_queue)
        demand_n = future * self.normal + sum(batch.bits for batch in terminal.normal_queue)
        generated = terminal.generated_critical_bits + terminal.generated_normal_bits + future * (
            self.model.critical + self.normal)
        delivered = terminal.delivered_critical_bits + terminal.delivered_normal_bits + delivered_c + delivered_n
        proposal = Proposal(terminal.id, actions[0], sequence[0], requested if actions[0] != 'detach' else 0.0,
                            (), w.snapshot.tick)
        return CandidatePath(proposal, sequence, segments, min(1.0, delivered_c / demand_c) if demand_c else 0.0,
                             min(1.0, delivered_n / demand_n) if demand_n else 0.0,
                             min(1.0, delivered / generated) if generated else None, cost, failures,
                             w.snapshot.tick, w.step, actions, switches)

    def _rollout(self, state: _State, choices: tuple[_Choice, ...], requested: float,
                 critical_queue: tuple[QueueBatch, ...], normal_queue: tuple[QueueBatch, ...],
                 normal_cap: float) -> tuple:
        w = self.w
        failures = np.zeros(w.samples, dtype=bool)
        if all(choice is None for choice in choices):
            failures.flags.writeable = False
            return (None,) * w.horizon, ('detach',) * w.horizon, (), 0.0, 0.0, 0.0, failures, 0
        delivered_c = delivered_n = weighted_delay = occupancy = 0.0
        actions, sequence, segments = [], [], []
        switches = 0
        physical, service = [], []
        # Each of the two offers is bounded by the request. Above their sum no
        # draw can bind or fail, even at the floating-point rounding boundary.
        # This is only a cache equivalence; tighter links retain their exact rates.
        model = self.model
        offer_bound = 2 * requested if requested > model.critical else requested
        for level, choice in enumerate(choices):
            row = model._row(level)
            settled, _ = model._settle(row, float(w.times[row]), state)
            sequence.append(model._link(settled, choice))
            actions.append('hold' if choice is _KEEP or (choice == settled.active and choice is not None
                                                         and settled.pending is None)
                           else 'detach' if choice is None else 'connect')
            arc = model.arc(level, state, choice)
            state = arc.end
            switches += arc.switches
            for part in arc.parts():
                profile = model.profile(part)
                physical.append((part, profile))
                supply = (None if part.serving is None or not requested else
                          _UNCONSTRAINED if profile.min_capacity >= offer_bound else profile)
                service.append((part.row, part.start, part.end, supply))
                if part.pending is not None:
                    failures |= profile.reservation_failed[1:]
        # FIFO evolution depends on the service envelope, not satellite/gateway
        # identities. Never reuse propagation delay, reservations or airtime.
        key = requested, critical_queue, normal_queue, normal_cap, tuple(service)
        projection = self._fifo_projections.get(key)
        if projection is None:
            projection = self._fifo_projections[key] = self._project_fifo(service, requested, critical_queue,
                                                                           normal_queue, normal_cap)
        bookings, shortfalls = projection
        failures |= shortfalls
        for index, now, end, planned, c, normal_bits, queue_ms in bookings:
            part, profile = physical[index]
            duration = end - now
            airtime, gateways, requests = {}, {}, []
            if profile.reserve_bps:
                pending = part.pending
                gateways[pending.gateway_id] = profile.reserve_bps
                if profile.reserve_air:
                    airtime[pending.sat_id] = profile.reserve_air
                    requests.append((model.site_id, pending.sat_id, profile.reserve_bps))
            utilization = profile.reservation_utilization
            if planned:
                sat, gateway = part.serving.sat_id, part.serving.gateway_id
                air = planned / (duration * profile.serving_rate)
                rate = planned / duration
                airtime[sat] = airtime.get(sat, 0.0) + air
                gateways[gateway] = gateways.get(gateway, 0.0) + rate
                requests.append((model.site_id, sat, rate))
                utilization += air / profile.airtime_pool
            total = c + normal_bits
            delay = None
            if total > 0:
                delay = profile.delay + queue_ms
                weighted_delay += total * delay
            occupancy += duration * min(1.0, utilization)
            delivered_c += c
            delivered_n += normal_bits
            segments.append(PathSegment(now, end, airtime, gateways, tuple(requests), c, normal_bits, delay))
        total = delivered_c + delivered_n
        delay = min(weighted_delay / (total * 90), 1.0) if total else 0.0
        alpha, beta, gamma, delta = w.weights
        risk = float(failures.mean()) if w.samples else 0.0
        cost = alpha * delay + beta * switches / w.horizon + gamma * occupancy / (w.times[-1] - w.times[0]) + delta * risk
        failures.flags.writeable = False
        return tuple(sequence), tuple(actions), tuple(segments), delivered_c, delivered_n, float(cost), failures, switches

    def _project_fifo(self, service, requested, critical_queue, normal_queue, normal_cap):
        w = self.w
        n = 1 + w.samples
        critical = _Queue(critical_queue, n, 0.5)
        normal = _Queue(normal_queue, n, _NORMAL_DEADLINE_S, normal_cap)
        shortfalls = np.zeros(w.samples, dtype=bool)
        average, draws = (slice(1, None), w.samples) if w.samples else (slice(0, 1), 1)
        full = requested > self.model.critical
        bookings, last_row = [], -1
        for index, (row, now, stop, supply) in enumerate(service):
            new_row = row != last_row
            last_row = row
            while not time_reached(now, stop):
                critical.expire(now)
                normal.expire(now)
                if new_row and row:
                    critical.enqueue(now, self.model.critical * w.cfg.dt_sim)
                    normal.enqueue(now, self.normal * w.cfg.dt_sim)
                    new_row = False
                end = next_boundary(now, stop, (critical.next_expiry, normal.next_expiry))
                duration = end - now
                planned = c = normal_bits = queue_ms = 0.0
                if supply is not None:
                    request = requested * duration
                    c_offer = np.minimum(critical.total, request)
                    if supply is _UNCONSTRAINED:
                        limit, c_used = request, c_offer
                    else:
                        allowed = supply.capacity * duration
                        offer = c_offer + np.minimum(normal.total, request - c_offer) if full else c_offer
                        shortfalls |= (offer > allowed + 1e-8)[1:]
                        limit = np.minimum(allowed, request) if full else None
                        c_used = np.minimum(c_offer, allowed)
                    if full:
                        n_used = np.minimum(normal.total, limit - c_used)
                        planned = float(c_used[0] + n_used[0])
                        np.minimum(c_used, planned, out=c_used)
                        np.minimum(n_used, planned - c_used, out=n_used)
                        normal_bits = float(n_used[average].sum() / draws)
                        normal_wait = normal.serve(n_used, now)
                    else:
                        planned = float(c_used[0])
                        np.minimum(c_used, planned, out=c_used)
                        normal.trim_empty()
                        normal_wait = None
                    c = float(c_used[average].sum() / draws)
                    waiting = critical.serve(c_used, now)
                    if normal_wait is not None:
                        waiting = normal_wait if waiting is None else waiting + normal_wait
                    total = c + normal_bits
                    if total > 0:
                        mean_wait = float(waiting[average].sum() / draws) if waiting is not None else 0.0
                        queue_ms = 1e3 * (duration / 2 + mean_wait / total)
                bookings.append((index, now, end, planned, c, normal_bits, queue_ms))
                now = end
        return bookings, shortfalls


class _Queue:
    """FIFO batches for one budget trajectory and all aligned stochastic draws."""

    def __init__(self, batches: tuple[QueueBatch, ...], n: int, deadline: float, cap: float = np.inf):
        self.batches: deque[tuple[float, float, np.ndarray]] = deque()
        self.total = np.zeros(n)
        self.deadline, self.cap = deadline, cap
        for batch in batches:
            self.batches.append((batch.arrived_s, batch.expires_s, np.full(n, batch.bits, dtype=float)))
            self.total += batch.bits

    @property
    def next_expiry(self) -> float | None:
        return self.batches[0][1] if self.batches else None

    def expire(self, now: float) -> None:
        if self.batches and time_reached(now, self.batches[0][1]):
            self.total -= self.batches.popleft()[2]
            while self.batches and time_reached(now, self.batches[0][1]):
                self.total -= self.batches.popleft()[2]
            np.maximum(self.total, 0, out=self.total)

    def enqueue(self, now: float, amount: float) -> None:
        if amount:
            bits = (np.full(self.total.shape, amount, dtype=float) if self.cap == np.inf else
                    np.minimum(amount, np.maximum(0, self.cap - self.total)))
            self.batches.append((now, now + self.deadline, bits))
            self.total += bits

    def serve(self, bits: np.ndarray, now: float) -> np.ndarray | None:
        """Consume the caller's scratch allocation; return bit-weighted FIFO wait."""
        wait = None
        self.total -= bits
        if len(self.batches) == 1:
            arrived, _, batch = self.batches[0]
            np.minimum(bits, batch, out=bits)
            batch -= bits
            if not batch.any():
                self.batches.popleft()
            return bits * (now - arrived) if now != arrived else None
        for arrived, _, batch in self.batches:
            if not bits.any():
                break
            take = np.minimum(bits, batch)
            bits -= take
            batch -= take
            if now != arrived:
                weighted = take * (now - arrived)
                if wait is None:
                    wait = weighted
                else:
                    wait += weighted
        self.trim_empty()
        return wait

    def trim_empty(self) -> None:
        while self.batches and not self.batches[0][2].any():
            self.batches.popleft()


def generate_paths(snapshot: DecisionSnapshot, forecast: ForecastView, cfg: SelectorConfig, *, risk: bool = True,
                   previous: Mapping[str, CandidatePath] | None = None) -> dict[str, list[CandidatePath]]:
    """Generate a finite column set; every commitment belongs to its chosen column."""
    window = _Window(snapshot, forecast, cfg, risk=risk, conservative=risk)
    pool = _GraphPool(window)
    result = {}
    for ue in sorted(snapshot.terminals, key=lambda terminal: terminal.id):
        graph = pool.for_terminal(ue)
        state = _State.from_terminal(ue)
        settled, _ = graph.model._settle(0, snapshot.time_s, state)
        cols = []
        seen = set()

        def add(choices: tuple[_Choice, ...], requested: float) -> None:
            key = choices, requested
            if key not in seen:
                seen.add(key)
                cols.append(graph.column(ue, state, choices, requested))

        modes = (ue.critical_bps + ue.normal_bps, ue.critical_bps) if ue.normal_bps else (ue.critical_bps,)
        for choice in graph.options(0, settled):
            if choice is None:
                continue
            for requested in modes:
                add(graph.after(0, state, settled, choice, requested).choices, requested)
        # With no executable first link, a later geometric recovery is still a
        # priced alternative to disconnecting for the entire horizon.
        if not cols and settled.active is None and settled.pending is None:
            recovery = graph.after(0, state, settled, None, modes[0]).choices
            if any(choice is not None for choice in recovery):
                add(recovery, modes[0])
        if settled.active is not None or settled.pending is not None:
            requested = modes[0] if ue.requested_rate_bps > ue.critical_bps else ue.critical_bps
            add((_KEEP,) * window.horizon, requested)
        if previous is not None and (prior := previous.get(ue.id)) is not None:
            requested = modes[0] if prior.proposal.requested_rate_bps > ue.critical_bps else ue.critical_bps
            tail = graph.checked_tail(state, prior, requested)
            if tail is not None and any(choice is not None for choice in tail):
                add(tail, requested)
        add((None,) * window.horizon, 0.0)
        result[ue.id] = cols
    return result
