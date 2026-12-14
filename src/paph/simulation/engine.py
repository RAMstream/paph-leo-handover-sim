"""One clock and one execution path for all selection policies."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields
from time import perf_counter
from types import MappingProxyType

import numpy as np

from paph.config import ExperimentConfig
from paph.environment.scenario import PhysicalFrame, ScenarioWorld
from paph.environment.traffic import TrafficQueues
from paph.execution.admission import Admission
from paph.execution.handover import HandoverState, next_boundary
from paph.execution.monitor import ExecutionMonitor
from paph.execution.scheduler import schedule
from paph.planning.predictor import RollingPredictor
from paph.simulation.metrics import summarize
from paph.simulation.types import (
    CAPACITY, PHYSICAL, SWITCH, DecisionSnapshot, Link, Proposal,
    RunProgress, Selector, SimulationResult, TerminalView, Trace,
)


class SimulationCancelled(Exception):
    """Cancellation was observed before the run could be completed."""


def _json_links(event: dict) -> dict[str, object]:
    return {key: _link_json(val) if isinstance(val, Link) else val for key, val in event.items()}


def _link_json(link: Link | None) -> dict[str, str] | None:
    if link is None:
        return None
    return {"sat_id": link.sat_id, "gateway_id": link.gateway_id}


def _proposal_event(proposal: Proposal, time_s: float) -> dict[str, object]:
    return {"type": "proposal", "time_s": time_s, "ue_id": proposal.ue_id,
            "action": proposal.action, "target": _link_json(proposal.target),
            "alternatives": [_link_json(link) for link in proposal.alternatives],
            "valid_tick": proposal.valid_tick, "requested_rate_bps": proposal.requested_rate_bps}


@dataclass(slots=True)
class _Segment:
    start_s: float
    end_s: float
    tick: int
    active_sat: np.ndarray
    active_gateway: np.ndarray
    pending_sat: np.ndarray
    pending_gateway: np.ndarray
    confirm_at_s: np.ndarray
    queue_bits: np.ndarray
    delivered_bits: np.ndarray
    critical_demand: np.ndarray
    shortage: np.ndarray
    outage_causes: np.ndarray
    sat_budget_s: np.ndarray
    sat_used_s: np.ndarray
    sat_reserved_s: np.ndarray
    gateway_budget_bits: np.ndarray
    gateway_used_bits: np.ndarray
    gateway_reserved_bits: np.ndarray


class _Runtime:
    def __init__(self, cfg: ExperimentConfig, world: ScenarioWorld):
        self.cfg = cfg
        self.world = world
        self.geometry = world.geometry
        self.terminals = tuple(sorted(cfg.terminals, key=lambda terminal: terminal.id))
        if tuple(terminal.id for terminal in self.terminals) != tuple(world.terminal_ids):
            raise ValueError("World and configuration use different terminal IDs")
        self.terminal_ids = tuple(world.terminal_ids)
        self.states = {ue.id: HandoverState(ue.id, ue.site_id) for ue in self.terminals}
        self.queues = {ue.id: TrafficQueues(2.0 * ue.traffic_profile.normal_bps) for ue in self.terminals}
        self.admission = Admission(self.states, cfg.execution)
        self.monitor = ExecutionMonitor(cfg.dt_sim, cfg.dt_plan)
        self.predictor = RollingPredictor(world.geometry, world.calibration, cfg.selector_config())
        self.steps = round(cfg.duration_s / cfg.dt_sim)
        self.decision_index = 0
        self.events: list[dict[str, object]] = []
        self.timing: list[dict[str, float]] = []
        self.segments: list[_Segment] = []
        self.latencies: list[tuple[float, float, float]] = []
        self.failed: set[tuple[str, str, object]] = set()
        self.generated = np.empty((self.steps, len(self.states), 2))
        self.dropped = np.zeros_like(self.generated)
        self.quantiles: tuple[int, np.ndarray, np.ndarray] | None = None

    def _record(self, events: Iterable[dict]) -> None:
        for event in events:
            if event["type"] == "confirm_failed":
                self.failed.add(("confirm_failed", event["ue_id"], event.get("target")))
            self.events.append(_json_links(event))

    def _enqueue(self, tick: int, now: float, rates: np.ndarray) -> dict[str, float]:
        self.generated[tick] = rates * self.cfg.dt_sim
        for uid, (critical, normal) in zip(self.terminal_ids, rates):
            self.queues[uid].enqueue(now, self.cfg.dt_sim, float(critical), float(normal))
        return {uid: float(critical) for uid, critical in zip(self.terminal_ids, rates[:, 0])}

    def _debt(self) -> dict[str, float]:
        return {uid: max(0.0, 0.95 * q.critical.generated_bits - q.critical.delivered_bits)
                / max(q.critical.generated_bits, 1.0) for uid, q in self.queues.items()}

    def _snapshot(self, frame: PhysicalFrame, rates: np.ndarray, floors: Mapping[str, float]) -> DecisionSnapshot:
        users = []
        for (uid, state), (critical, normal) in zip(self.states.items(), rates):
            q = self.queues[uid]
            users.append(TerminalView(uid, state.site_id, state.active, state.pending, state.confirm_at_s,
                                      state.dwell_until_s, state.interrupted_until_s, state.pending_origin,
                                      state.requested_rate_bps, float(critical), float(normal),
                                      q.critical.snapshot(), q.normal.snapshot(), q.critical.generated_bits,
                                      q.normal.generated_bits, q.critical.delivered_bits, q.normal.delivered_bits))
        active = self.admission.active_floors(frame, floors)
        pending = self.admission.reservations(frame, floors)
        return DecisionSnapshot(frame.tick, frame.time_s, self.decision_index, tuple(users), frame,
                                MappingProxyType(active.sat_airtime), MappingProxyType(pending.sat_airtime),
                                MappingProxyType(active.gateway_bits), MappingProxyType(pending.gateway_bits))

    def _trigger(self, frame: PhysicalFrame, deviations: Mapping[str, float]) -> str | None:
        faults = self.failed
        self.failed = set()
        for uid, state in self.states.items():
            if state.last_lost is not None and frame.rate(state.site_id, state.last_lost) <= 0:
                faults.add(("hard_fault", uid, state.last_lost))
        return self.monitor.evaluate(frame.tick, faults=faults, deviations=deviations)

    def _decide(self, selector: Selector, snapshot: DecisionSnapshot, floors: Mapping[str, float],
                trigger: str, check_cancel: Callable[[], None]) -> None:
        frame = snapshot.frame
        start = perf_counter()
        forecast = self.predictor.forecast(frame.tick, self.cfg.horizon_steps,
                                           sample=getattr(selector, "requires_joint_samples", False))
        predicted = perf_counter()
        batch = selector.propose(snapshot, forecast)
        proposed = perf_counter()
        check_cancel()
        if forecast.budget_load is not None and forecast.budget_rate_bps is not None:
            self.quantiles = frame.tick, forecast.budget_load, forecast.budget_rate_bps
        self.events.append({"type": "decision", "time_s": frame.time_s, "tick": frame.tick,
                            "decision_index": self.decision_index, "trigger": trigger,
                            "diagnostics": dict(batch.diagnostics)})
        for proposal in sorted(batch.proposals, key=lambda p: p.ue_id):
            self.events.append(_proposal_event(proposal, frame.time_s))
        self._record(self.admission.apply(batch.proposals, frame, frame.time_s, self.decision_index,
                                          floors, self._debt(), tick=frame.tick))
        finish = perf_counter()
        self.timing.append({"time_s": frame.time_s, "prediction_ms": (predicted - start) * 1e3,
                            "selection_ms": (proposed - predicted) * 1e3,
                            "admission_ms": (finish - proposed) * 1e3,
                            "decision_ms": (finish - start) * 1e3, **batch.timing_ms})
        self.decision_index += 1

    def _next(self, now: float, end: float) -> float:
        def boundaries():
            for state, q in zip(self.states.values(), self.queues.values()):
                yield state.confirm_at_s
                yield state.interrupted_until_s
                yield q.critical.next_expiry
                yield q.normal.next_expiry
        return next_boundary(now, end, boundaries())

    def _serve(self, frame: PhysicalFrame, now: float, end: float, floors: Mapping[str, float]) -> None:
        res = self.admission.reservations(frame, floors)
        started = perf_counter()
        allocation = schedule(self.states, frame, now, end, self.queues, res,
                              critical_only=self.admission.active_shortage(frame, floors))
        schedule_ms = (perf_counter() - started) * 1e3
        if self.timing and self.timing[-1]["time_s"] == now:
            self.timing[-1]["scheduler_ms"] = schedule_ms
        dt = end - now
        n = len(self.states)
        association = np.full((4, n), -1, dtype=np.int32)
        confirm = np.full(n, -1.0)
        queued = np.empty((n, 2))
        delivered = np.zeros((n, 2))
        demand = np.zeros(n, dtype=bool)
        shortage = np.zeros(n, dtype=bool)
        causes = np.zeros(n, dtype=np.uint8)
        no_paths: dict[str, bool] = {}
        for i, (uid, state) in enumerate(self.states.items()):
            traffic = self.queues[uid]
            demand[i] = traffic.critical.bits > 0
            if state.pending is not None:
                association[2, i] = self.geometry.sat_index[state.pending.sat_id]
                association[3, i] = self.geometry.gateway_index[state.pending.gateway_id]
                confirm[i] = state.confirm_at_s
            if state.active is not None:
                association[0, i] = self.geometry.sat_index[state.active.sat_id]
                association[1, i] = self.geometry.gateway_index[state.active.gateway_id]
                prop_ms = frame.delay_ms(state.site_id, state.active)
                for priority, (queue, amount) in enumerate(((traffic.critical, allocation.critical_bits.get(uid, 0.0)),
                                                             (traffic.normal, allocation.normal_bits.get(uid, 0.0)))):
                    if amount <= 0:
                        continue
                    cursor = now
                    for batch in queue.serve(amount, now):
                        segment_end = min(end, cursor + dt * batch.bits / amount)
                        self.latencies.append((prop_ms + (cursor - batch.arrived_s) * 1e3,
                                               prop_ms + (segment_end - batch.arrived_s) * 1e3, batch.bits))
                        delivered[i, priority] += batch.bits
                        cursor = segment_end
            queued[i] = (traffic.critical.bits, traffic.normal.bits)
            shortage[i] = 0 < delivered[i, 0] and uid in allocation.shortage
            if demand[i] and delivered[i, 0] <= 0:
                if now < state.interrupted_until_s or (state.active is None and state.pending is not None):
                    causes[i] |= SWITCH
                if state.active is None:
                    if state.site_id not in no_paths:
                        no_paths[state.site_id] = not frame.ordered_links(state.site_id)
                    if (no_paths[state.site_id] or (state.last_lost is not None and
                        frame.rate(state.site_id, state.last_lost) <= 0)):
                        causes[i] |= PHYSICAL
                elif frame.rate(state.site_id, state.active) <= 0:
                    causes[i] |= PHYSICAL
                elif (frame.sat_airtime_fraction(state.active.sat_id) <= 0 or
                      frame.gateway_capacity(state.active.gateway_id) <= 0):
                    causes[i] |= CAPACITY
                if not causes[i]:
                    causes[i] = CAPACITY
        sat_ids = self.geometry.sat_ids
        gateways = self.geometry.gateway_ids
        self.segments.append(_Segment(
            now, end, frame.tick, *association, confirm, queued, delivered, demand, shortage, causes,
            np.fromiter((frame.sat_airtime_fraction(s) * dt for s in sat_ids), dtype=float, count=len(sat_ids)),
            np.fromiter((allocation.usage.sat_airtime.get(s, 0.0) for s in sat_ids), dtype=float, count=len(sat_ids)),
            np.fromiter((res.sat_airtime.get(s, 0.0) * dt for s in sat_ids), dtype=float, count=len(sat_ids)),
            np.array([frame.gateway_capacity(g) * dt for g in gateways]),
            np.array([allocation.usage.gateway_bits.get(g, 0.0) for g in gateways]),
            np.array([res.gateway_bits.get(g, 0.0) * dt for g in gateways]),
        ))

    def _dropped_totals(self) -> np.ndarray:
        return np.array([(q.critical.dropped_bits, q.normal.dropped_bits) for q in self.queues.values()])

    def tick(self, tick: int, selector: Selector, check_cancel: Callable[[], None]) -> None:
        frame = self.world.frame(tick)
        if self.quantiles is not None:
            issued, upper_load, lower_rate = self.quantiles
            offset = tick - issued
            if 0 < offset < len(upper_load):
                actual_load = frame.background_load[self.geometry.sat_gather]
                visible = self.geometry.elevation_deg[tick] >= self.cfg.resources.min_elev_deg
                self.events.append({
                    "type": "forecast_verification", "time_s": frame.time_s, "issued_tick": issued,
                    "load_hits": int(np.count_nonzero(actual_load <= upper_load[offset])),
                    "load_count": int(actual_load.size),
                    "rate_hits": int(np.count_nonzero(visible & (frame.rate_bps >= lower_rate[offset]))),
                    "rate_count": int(np.count_nonzero(visible)),
                })
        now = frame.time_s
        end = (tick + 1) * self.cfg.dt_sim
        rates = self.world.arrival_rates_bps[tick]
        before = self._dropped_totals()
        for q in self.queues.values():
            q.expire(now)
        floors = self._enqueue(tick, now, rates)
        self._record(self.admission.settle(now, frame, floors, self._debt(), self.decision_index))
        associations = ((uid, state.site_id, state.active) for uid, state in self.states.items())
        observation = self.predictor.observe_frame(frame, self.decision_index, associations)
        trigger = self._trigger(frame, observation.standardized_deviations)
        if trigger is not None:
            snapshot = self._snapshot(frame, rates, floors)
            self._decide(selector, snapshot, floors, trigger, check_cancel)
        while now < end:
            next_ = self._next(now, end)
            self._serve(frame, now, next_, floors)
            now = next_
            if now < end:
                for q in self.queues.values():
                    q.expire(now)
                self._record(self.admission.settle(now, frame, floors, self._debt(), self.decision_index))
        self.dropped[tick] = self._dropped_totals() - before

    def finish(self) -> SimulationResult:
        before = self._dropped_totals()
        for q in self.queues.values():
            q.expire(self.cfg.duration_s)
        self.dropped[-1] += self._dropped_totals() - before
        pending = np.array([(q.critical.bits, q.normal.bits) for q in self.queues.values()])
        trace = Trace(**{name: np.asarray([getattr(r, name) for r in self.segments])
                         for name in (f.name for f in fields(_Segment))}, generated_bits=self.generated,
                      dropped_bits=self.dropped, pending_bits=pending,
                      latency_samples=np.asarray(self.latencies, dtype=float).reshape(-1, 3))
        for index, event in enumerate(self.events):
            event["event_id"] = index + 1
        summary = summarize(trace, self.events, self.terminal_ids, self.geometry.sat_ids, self.geometry.gateway_ids)
        return SimulationResult(trace, self.events, self.timing, summary)


def run_simulation(selector: Selector, world: ScenarioWorld, cfg: ExperimentConfig, *,
                   progress: Callable[[RunProgress], None] | None = None,
                   cancelled: Callable[[], bool] | None = None) -> SimulationResult:
    def check_cancel() -> None:
        if cancelled is not None and cancelled():
            raise SimulationCancelled

    runtime = _Runtime(cfg, world)
    if progress is not None:
        progress(RunProgress(0, runtime.steps))
    for tick in range(runtime.steps):
        check_cancel()
        runtime.tick(tick, selector, check_cancel)
        if progress is not None:
            progress(RunProgress(tick + 1, runtime.steps))
    check_cancel()
    return runtime.finish()
