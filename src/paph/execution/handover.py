"""Terminal association state and a shared absolute-time segment rule."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite, ulp

from paph.simulation.types import Link


def time_reached(now: float, instant: float) -> bool:
    """Compare clocks derived from different sums of microsteps and durations."""
    return instant <= now or (
        isfinite(instant) and instant - now <= 4 * ulp(max(abs(instant), abs(now)))
    )


def next_boundary(now: float, end: float, boundaries: Iterable[float | None]) -> float:
    """Return the first future event strictly inside the segment, or its end."""
    for instant in boundaries:
        # Most timers have expired or fall after this microstep. Only an
        # interior instant needs the four-ULP checks against both clock edges.
        if instant is None or instant <= now or end <= instant:
            continue
        if not time_reached(now, instant) and not time_reached(instant, end):
            end = instant
    return end


@dataclass(slots=True)
class HandoverState:
    ue_id: str
    site_id: str
    active: Link | None = None
    pending: Link | None = None
    pending_origin: Link | None = None
    confirm_at_s: float | None = None
    dwell_until_s: float = 0.0
    interrupted_until_s: float = 0.0
    requested_rate_bps: float = 0.0
    ever_connected: bool = False
    last_lost: Link | None = None

    def clear_pending(self) -> None:
        self.pending = None
        self.pending_origin = None
        self.confirm_at_s = None

    def interrupted(self, now: float) -> bool:
        return not time_reached(now, self.interrupted_until_s)


    def confirm_due(self, now: float) -> bool:
        return self.confirm_at_s is not None and time_reached(now, self.confirm_at_s)