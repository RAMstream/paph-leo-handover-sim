"""Shared admission and confirmation of terminal paths against two resource pools."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from math import isclose, isfinite
from typing import TYPE_CHECKING

from paph.config import ExecutionConfig
from paph.execution.fallback import candidate_links
from paph.execution.handover import HandoverState, time_reached
from paph.simulation.types import Link, Proposal

if TYPE_CHECKING:
    from paph.environment.scenario import PhysicalFrame

ExecutionEvent = dict[str, object]


@dataclass(slots=True)
class ResourceUsage:
    """Separate radio airtime and gateway traffic. Admission rates are per second."""

    sat_airtime: dict[str, float] = field(default_factory=dict)
    gateway_bits: dict[str, float] = field(default_factory=dict)

    def add(self, link: Link, airtime: float, bits: float) -> None:
        if airtime:
            self.sat_airtime[link.sat_id] = self.sat_airtime.get(link.sat_id, 0.0) + airtime
        if bits:
            self.gateway_bits[link.gateway_id] = self.gateway_bits.get(link.gateway_id, 0.0) + bits

    def remove(self, link: Link, airtime: float, bits: float) -> None:
        for pool, key, cost in (
            (self.sat_airtime, link.sat_id, airtime),
            (self.gateway_bits, link.gateway_id, bits),
        ):
            if cost:
                remaining = pool.get(key, 0.0) - cost
                if remaining > 0.0:
                    pool[key] = remaining
                else:
                    pool.pop(key, None)


def _exceeds(used: float, budget: float) -> bool:
    return used > budget and not isclose(used, budget, rel_tol=1e-12)


def _usable(frame: PhysicalFrame, state: HandoverState, link: Link) -> bool:
    return (
        frame.rate(state.site_id, link) > 0
        and frame.sat_airtime_fraction(link.sat_id) > 0
        and frame.gateway_capacity(link.gateway_id) > 0
    )


def _event(kind: str, now: float, state: HandoverState, **details: object) -> ExecutionEvent:
    return {"type": kind, "time_s": now, "ue_id": state.ue_id, **details}


class Admission:
    def __init__(self, states: Mapping[str, HandoverState], config: ExecutionConfig) -> None:
        self.states = states
        self.config = config
        self.ids = tuple(sorted(states))
        self._rank = {ue: rank for rank, ue in enumerate(self.ids)}

    def _priority(self, debts: Mapping[str, float], decision_index: int) -> list[str]:
        count = len(self.ids)
        return sorted(self.ids, key=lambda ue: (-debts[ue], (self._rank[ue] - decision_index) % count))

    @staticmethod
    def _pending_airtime(state: HandoverState, link: Link, rate: float, floor: float) -> float:
        # A second gateway to the same satellite requires no additional access airtime.
        return 0.0 if state.active is not None and state.active.sat_id == link.sat_id else floor / rate

    def active_floors(self, frame: PhysicalFrame, floors: Mapping[str, float]) -> ResourceUsage:
        usage = ResourceUsage()
        for ue in self.ids:
            state = self.states[ue]
            if state.active is not None and (rate := frame.rate(state.site_id, state.active)) > 0:
                floor = floors[ue]
                usage.add(state.active, floor / rate, floor)
        return usage

    def reservations(self, frame: PhysicalFrame, floors: Mapping[str, float]) -> ResourceUsage:
        usage = ResourceUsage()
        for ue in self.ids:
            state = self.states[ue]
            if state.pending is not None and (rate := frame.rate(state.site_id, state.pending)) > 0:
                floor = floors[ue]
                usage.add(state.pending, self._pending_airtime(state, state.pending, rate, floor), floor)
        return usage

    @staticmethod
    def _overloads(frame: PhysicalFrame, usage: ResourceUsage) -> tuple[set[str], set[str]]:
        return (
            {sat for sat, air in usage.sat_airtime.items() if _exceeds(air, frame.sat_airtime_fraction(sat))},
            {gw for gw, bits in usage.gateway_bits.items() if _exceeds(bits, frame.gateway_capacity(gw))},
        )

    def active_shortage(self, frame: PhysicalFrame, floors: Mapping[str, float]) -> bool:
        return any(self._overloads(frame, self.active_floors(frame, floors)))

    def _clear_pending(self, state: HandoverState, now: float, kind: str, reason: str) -> ExecutionEvent:
        target = state.pending
        state.clear_pending()
        return _event(kind, now, state, target=target, active=state.active, reason=reason)

    def _reconcile(
        self, now: float, frame: PhysicalFrame, floors: Mapping[str, float], priority: list[str],
        events: list[ExecutionEvent],
    ) -> ResourceUsage:
        usage = self.active_floors(frame, floors)
        pending: list[tuple[HandoverState, Link, float, float]] = []
        for ue in reversed(priority):
            state = self.states[ue]
            target = state.pending
            if target is None:
                continue
            rate = frame.rate(state.site_id, target)
            if rate <= 0:
                events.append(self._clear_pending(state, now, "confirm_failed", "physical"))
                continue
            if frame.sat_airtime_fraction(target.sat_id) <= 0 or frame.gateway_capacity(target.gateway_id) <= 0:
                kind = "confirm_failed" if state.confirm_due(now) else "cancel"
                events.append(self._clear_pending(state, now, kind, "capacity"))
                continue
            floor = floors[ue]
            airtime = self._pending_airtime(state, target, rate, floor)
            pending.append((state, target, airtime, floor))
            usage.add(target, airtime, floor)

        # Keep higher-priority preparations unless releasing lower-priority ones is insufficient.
        sats, gateways = self._overloads(frame, usage)
        for state, target, airtime, bits in pending:
            if not sats and not gateways:
                break
            if (airtime and target.sat_id in sats) or (bits and target.gateway_id in gateways):
                kind = "confirm_failed" if state.confirm_due(now) else "cancel"
                events.append(self._clear_pending(state, now, kind, "capacity"))
                usage.remove(target, airtime, bits)
                if not _exceeds(usage.sat_airtime.get(target.sat_id, 0.0), frame.sat_airtime_fraction(target.sat_id)):
                    sats.discard(target.sat_id)
                if not _exceeds(usage.gateway_bits.get(target.gateway_id, 0.0), frame.gateway_capacity(target.gateway_id)):
                    gateways.discard(target.gateway_id)
        return usage

    def _confirm(self, state: HandoverState, target: Link, now: float) -> ExecutionEvent:
        origin = state.pending_origin
        if origin is None:
            kind = "reconnected" if state.ever_connected else "connected"
        elif origin.sat_id != target.sat_id:
            kind = "satellite_switch"
        elif origin.gateway_id != target.gateway_id:
            kind = "gateway_switch"
        else:
            kind = "reconnected"
        state.active = target
        state.clear_pending()
        state.ever_connected = True
        state.last_lost = None
        state.dwell_until_s = now + self.config.dwell_s
        if self.config.mode == "mbb":
            state.interrupted_until_s = max(state.interrupted_until_s, now + self.config.mbb_hit_s)
        return _event(kind, now, state, previous=origin, target=target, active=target)

    def settle(
        self, now: float, frame: PhysicalFrame, floors: Mapping[str, float], debts: Mapping[str, float],
        decision_index: int,
    ) -> list[ExecutionEvent]:
        """Release invalid paths and check reservations before committing due confirmations."""
        events: list[ExecutionEvent] = []
        has_pending = False
        for ue in self.ids:
            state = self.states[ue]
            has_pending |= state.pending is not None
            active = state.active
            if active is not None and frame.rate(state.site_id, active) <= 0:
                state.active = None
                state.last_lost = active
                events.append(_event("active_lost", now, state, previous=active, reason="physical"))
        if not has_pending:
            return events
        priority = self._priority(debts, decision_index)
        self._reconcile(now, frame, floors, priority, events)
        for ue in priority:
            state = self.states[ue]
            if state.pending is not None and state.confirm_due(now):
                events.append(self._confirm(state, state.pending, now))
        return events

    def apply(
        self, proposals: Iterable[Proposal], frame: PhysicalFrame, time_s: float, decision_index: int,
        floors: Mapping[str, float], debts: Mapping[str, float], *, tick: int,
    ) -> list[ExecutionEvent]:
        """Apply all releases before evaluating any new reservation."""
        now = time_s
        events: list[ExecutionEvent] = []
        valid: dict[str, Proposal] = {}
        for proposal in proposals:
            ue = proposal.ue_id
            if proposal.valid_tick != tick:
                continue
            if ue not in self.states or ue in valid:
                raise ValueError(f"unknown or duplicate proposal terminal: {ue}")
            if not isfinite(proposal.requested_rate_bps) or proposal.requested_rate_bps < 0:
                raise ValueError(f"invalid requested rate for terminal: {ue}")
            valid[ue] = proposal

        priority = self._priority(debts, decision_index)
        requests: dict[str, tuple[Link, tuple[Link, ...], Link | None]] = {}
        for ue in priority:
            proposal = valid.get(ue)
            if proposal is None:
                continue
            state = self.states[ue]
            active = state.active
            if proposal.action == "hold":
                state.requested_rate_bps = proposal.requested_rate_bps
                continue
            if proposal.action == "detach":
                if state.pending is not None:
                    events.append(self._clear_pending(state, now, "cancel", "detach"))
                if active is not None:
                    events.append(_event("detached", now, state, previous=active))
                state.active = None
                state.last_lost = None
                state.requested_rate_bps = 0.0
                continue
            target = proposal.target
            if target is None:
                raise ValueError(f"connect requires a target for terminal: {ue}")
            state.requested_rate_bps = proposal.requested_rate_bps
            if target == state.pending:
                continue
            if target == active:
                if state.pending is not None:
                    events.append(self._clear_pending(state, now, "cancel", "keep_active"))
                continue
            if active is not None and not time_reached(now, state.dwell_until_s) and _usable(frame, state, active):
                events.append(_event("dwell_blocked", now, state, target=target, active=active))
                continue
            origin = active if active is not None else state.pending_origin
            if state.pending is not None:
                events.append(self._clear_pending(state, now, "cancel", "redirect"))
            if self.config.mode == "bbm" and active is not None:
                first_usable = next((link for link in candidate_links(target, proposal.alternatives)
                                     if _usable(frame, state, link)), None)
                if first_usable is not None and first_usable != active:
                    state.active = None
                    state.interrupted_until_s = max(state.interrupted_until_s, now + self.config.bbm_hit_s)
                    events.append(_event("break", now, state, previous=active, target=first_usable))
            requests[ue] = target, proposal.alternatives, origin

        usage = self._reconcile(now, frame, floors, priority, events)
        for ue in priority:
            if ue not in requests:
                continue
            state = self.states[ue]
            primary, alternatives, origin = requests[ue]
            floor = floors[ue]
            for target in candidate_links(primary, alternatives):
                rate = frame.rate(state.site_id, target)
                if rate <= 0:
                    events.append(_event("unavailable", now, state, target=target, reason="physical"))
                    continue
                if target != state.active:
                    airtime = self._pending_airtime(state, target, rate, floor)
                    sat = frame.sat_airtime_fraction(target.sat_id)
                    gateway = frame.gateway_capacity(target.gateway_id)
                    if (sat <= 0 or gateway <= 0
                            or (airtime and _exceeds(usage.sat_airtime.get(target.sat_id, 0.0) + airtime, sat))
                            or (floor and _exceeds(usage.gateway_bits.get(target.gateway_id, 0.0) + floor, gateway))):
                        events.append(_event("capacity_rejected", now, state, target=target))
                        continue
                    usage.add(target, airtime, floor)
                    state.pending = target
                    state.pending_origin = origin
                    state.confirm_at_s = now + self.config.confirm_delay_s
                    events.append(_event("prepare", now, state, target=target, active=state.active,
                                         confirm_at_s=state.confirm_at_s))
                if target != primary:
                    events.append(_event("fallback", now, state, preferred=primary, target=target))
                break
        # Zero-delay confirmation still follows admission of the whole batch.
        for ue in priority:
            state = self.states[ue]
            if state.pending is not None and state.confirm_due(now):
                events.append(self._confirm(state, state.pending, now))
        return events
