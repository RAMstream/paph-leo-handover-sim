"""Public decision inputs and numeric traces. No type exposes future stochastic inputs."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Literal, Protocol, TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from paph.environment.scenario import PhysicalFrame
    from paph.environment.orbit import OrbitGeometry


@dataclass(frozen=True, order=True, slots=True)
class Link:
    sat_id: str
    gateway_id: str


@dataclass(frozen=True, slots=True)
class QueueBatch:
    arrived_s: float
    expires_s: float
    bits: float


@dataclass(frozen=True, slots=True)
class TerminalView:
    id: str
    site_id: str
    active: Link | None
    pending: Link | None
    confirm_at_s: float | None
    dwell_until_s: float
    interrupted_until_s: float
    pending_origin: Link | None
    requested_rate_bps: float
    critical_bps: float
    normal_bps: float
    critical_queue: tuple[QueueBatch, ...]
    normal_queue: tuple[QueueBatch, ...]
    generated_critical_bits: float
    generated_normal_bits: float
    delivered_critical_bits: float
    delivered_normal_bits: float

    @property
    def critical_debt(self) -> float:
        generated = self.generated_critical_bits
        return max(0.0, 0.95 * generated - self.delivered_critical_bits) / max(generated, 1.0)

    @property
    def service_debt(self) -> float:
        generated = self.generated_critical_bits + self.generated_normal_bits
        delivered = self.delivered_critical_bits + self.delivered_normal_bits
        return max(0.0, 0.95 * generated - delivered) / max(generated, 1.0)


@dataclass(frozen=True, slots=True)
class DecisionSnapshot:
    tick: int
    time_s: float
    decision_index: int
    terminals: tuple[TerminalView, ...]
    frame: PhysicalFrame
    active_airtime: Mapping[str, float]
    pending_airtime: Mapping[str, float]
    active_gateway_bps: Mapping[str, float]
    pending_gateway_bps: Mapping[str, float]


@dataclass(frozen=True, slots=True)
class ForecastView:
    start_tick: int
    horizon_steps: int
    step_ticks: int
    geometry: OrbitGeometry
    # Each row is a microstep, indexed relative to start_tick, not a planning layer.
    load: np.ndarray                       # [microstep, compact_sat]
    rate_bps: np.ndarray                   # [microstep, site, compact_sat]
    feeder_up: np.ndarray                  # [microstep, compact_sat, gateway]
    gateway_bps: np.ndarray                # [gateway], current observed capacities
    sample_load: np.ndarray | None = None  # [sample, microstep, compact_sat]
    sample_rate_bps: np.ndarray | None = None
    budget_load: np.ndarray | None = None
    budget_rate_bps: np.ndarray | None = None


@dataclass(frozen=True, slots=True)
class Proposal:
    ue_id: str
    action: Literal["hold", "connect", "detach"]
    target: Link | None
    requested_rate_bps: float
    alternatives: tuple[Link, ...]
    valid_tick: int

    @property
    def target_sat_id(self) -> str | None:
        return self.target.sat_id if self.target is not None else None

    @property
    def target_gateway_id(self) -> str | None:
        return self.target.gateway_id if self.target is not None else None


@dataclass(frozen=True, slots=True)
class ProposalBatch:
    proposals: tuple[Proposal, ...]
    diagnostics: Mapping[str, object] = field(default_factory=dict)
    timing_ms: Mapping[str, float] = field(default_factory=dict)


class Selector(Protocol):
    def propose(self, snapshot: DecisionSnapshot, forecast: ForecastView) -> ProposalBatch: ...


@dataclass(frozen=True, slots=True)
class RunProgress:
    tick: int
    total_ticks: int


# Cause flags can overlap; outage is their union, restricted to critical-demand time.
PHYSICAL = 1
CAPACITY = 2
SWITCH = 4


@dataclass(frozen=True, slots=True)
class Trace:
    start_s: np.ndarray
    end_s: np.ndarray
    tick: np.ndarray
    active_sat: np.ndarray             # [segment, UE]; missing is encoded only here
    active_gateway: np.ndarray
    pending_sat: np.ndarray
    pending_gateway: np.ndarray
    confirm_at_s: np.ndarray           # [segment, UE]; -1 when preparation is absent
    queue_bits: np.ndarray             # [segment, UE, priority]
    delivered_bits: np.ndarray         # [segment, UE, priority]
    critical_demand: np.ndarray        # [segment, UE]
    shortage: np.ndarray
    outage_causes: np.ndarray
    sat_budget_s: np.ndarray           # [segment, compact_sat]
    sat_used_s: np.ndarray
    sat_reserved_s: np.ndarray
    gateway_budget_bits: np.ndarray   # [segment, gateway]
    gateway_used_bits: np.ndarray
    gateway_reserved_bits: np.ndarray
    generated_bits: np.ndarray         # [tick, UE, priority]
    dropped_bits: np.ndarray          # [tick, UE, priority], including tail expiry
    pending_bits: np.ndarray          # [UE, priority], end of run
    latency_samples: np.ndarray       # [delivery batch, (first_ms, last_ms, bits)]

    def arrays(self) -> dict[str, np.ndarray]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(slots=True)
class SimulationResult:
    trace: Trace
    events: list[dict[str, object]]
    timing: list[dict[str, float]]
    summary: dict[str, object]
