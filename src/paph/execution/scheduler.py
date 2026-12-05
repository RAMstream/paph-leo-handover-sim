"""Critical-first max-min demand satisfaction with radio and gateway budgets."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from math import isclose
from typing import TYPE_CHECKING

from paph.environment.traffic import TrafficQueues
from paph.execution.admission import ResourceUsage
from paph.execution.handover import HandoverState
from paph.simulation.types import Link

if TYPE_CHECKING:
    from paph.environment.scenario import PhysicalFrame


@dataclass(slots=True)
class Allocation:
    critical_bits: dict[str, float]
    normal_bits: dict[str, float]
    shortage: set[str]
    usage: ResourceUsage  # Totals over the segment, not per-second rates.


def _fill(
    demand: dict[str, float], paths: dict[str, tuple[Link, float]],
    airtime: dict[str, float], gateway_bits: dict[str, float],
) -> dict[str, float]:
    """Raise the common satisfaction fraction until a resource or demand binds."""
    pending = list(demand)
    served: dict[str, float] = {}
    fraction = 0.0
    while pending:
        sat_demand: dict[str, float] = {}
        gateway_demand: dict[str, float] = {}
        for ue in pending:
            link, rate = paths[ue]
            bits = demand[ue]
            sat_demand[link.sat_id] = sat_demand.get(link.sat_id, 0.0) + bits / rate
            gateway_demand[link.gateway_id] = gateway_demand.get(link.gateway_id, 0.0) + bits
        sat_steps = {sat: airtime[sat] / value for sat, value in sat_demand.items() if value > 0}
        gateway_steps = {gw: gateway_bits[gw] / value for gw, value in gateway_demand.items()}
        increment = min(1.0 - fraction, *sat_steps.values(), *gateway_steps.values())
        fraction += increment
        binding_sats = {sat for sat, value in sat_steps.items() if value == increment}
        binding_gateways = {gw for gw, value in gateway_steps.items() if value == increment}
        for sat, value in sat_demand.items():
            if sat in binding_sats:
                airtime[sat] = 0.0
            elif increment:
                airtime[sat] = max(0.0, airtime[sat] - increment * value)
        for gw, value in gateway_demand.items():
            if gw in binding_gateways:
                gateway_bits[gw] = 0.0
            elif increment:
                gateway_bits[gw] = max(0.0, gateway_bits[gw] - increment * value)
        remaining = []
        for ue in pending:
            link, _ = paths[ue]
            if fraction >= 1 or link.sat_id in binding_sats or link.gateway_id in binding_gateways:
                served[ue] = demand[ue] * fraction
            else:
                remaining.append(ue)
        pending = remaining
    return served


def schedule(
    states: Mapping[str, HandoverState], frame: PhysicalFrame, now: float, end: float,
    traffic: Mapping[str, TrafficQueues], reservations: ResourceUsage, *, critical_only: bool = False,
) -> Allocation:
    """Allocate both classes over an event-free half-open service segment."""
    duration = end - now
    paths: dict[str, tuple[Link, float]] = {}
    airtime: dict[str, float] = {}
    gateway_bits: dict[str, float] = {}
    critical_demand: dict[str, float] = {}
    for ue in sorted(states):
        state = states[ue]
        link = state.active
        if link is None or state.interrupted(now) or state.requested_rate_bps <= 0:
            continue
        rate = frame.rate(state.site_id, link)
        if rate <= 0:
            continue
        paths[ue] = link, rate
        sat, gateway = link.sat_id, link.gateway_id
        if sat not in airtime:
            airtime[sat] = max(0.0, frame.sat_airtime_fraction(sat) - reservations.sat_airtime.get(sat, 0.0)) * duration
        if gateway not in gateway_bits:
            gateway_bits[gateway] = max(0.0, frame.gateway_capacity(gateway) - reservations.gateway_bits.get(gateway, 0.0)) * duration
        critical = min(traffic[ue].critical.bits, state.requested_rate_bps * duration)
        if critical > 0:
            critical_demand[ue] = critical

    critical_bits = _fill(critical_demand, paths, airtime, gateway_bits)
    shortage = {ue for ue, demand in critical_demand.items()
                if not isclose(critical_bits[ue], demand, rel_tol=1e-12)}
    normal_demand: dict[str, float] = {}
    if not critical_only:
        for ue in paths:
            queues = traffic[ue]
            requested = states[ue].requested_rate_bps
            if requested > queues.critical_bps:
                normal = min(queues.normal.bits, requested * duration - critical_bits.get(ue, 0.0))
                if normal > 0:
                    normal_demand[ue] = normal
    normal_bits = _fill(normal_demand, paths, airtime, gateway_bits)
    usage = ResourceUsage()
    for ue, (link, rate) in paths.items():
        delivered = critical_bits.get(ue, 0.0) + normal_bits.get(ue, 0.0)
        usage.add(link, delivered / rate, delivered)
    return Allocation(critical_bits, normal_bits, shortage, usage)
