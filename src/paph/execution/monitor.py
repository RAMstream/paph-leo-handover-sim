"""Periodic, persistent-deviation and hard-event triggers for batch decisions."""
from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping
from math import inf

from paph.execution.handover import time_reached


class ExecutionMonitor:
    def __init__(
        self, dt_sim: float, dt_plan: float, *, soft_trigger_sigma: float = 1.8,
        soft_trigger_persist: int = 3, replan_cooldown_s: float = 2.0,
    ) -> None:
        self.dt_sim = dt_sim
        self.plan_ticks = round(dt_plan / dt_sim)
        self.sigma = soft_trigger_sigma
        self.persistence = soft_trigger_persist
        self.cooldown_s = replan_cooldown_s
        self._fault_triggers: dict[Hashable, float] = {}
        self._streaks: dict[str, int] = {}
        self._last_decision = -inf

    def evaluate(
        self, tick: int, faults: Iterable[Hashable] = (),
        deviations: Mapping[str, float] | Iterable[tuple[str, float]] = (),
    ) -> str | None:
        """A fault key identifies one cause/terminal/path; deviations are in sigma units."""
        now = tick * self.dt_sim
        self._fault_triggers = {key: self._fault_triggers.get(key, -inf) for key in faults}
        hard = False
        failed = False
        for key, last in self._fault_triggers.items():
            if time_reached(now, last + self.cooldown_s):
                hard = True
                failed |= isinstance(key, tuple) and bool(key) and key[0] == "confirm_failed"
                self._fault_triggers[key] = now

        observations = deviations.items() if isinstance(deviations, Mapping) else deviations
        self._streaks = {ue: self._streaks.get(ue, 0) + 1 for ue, residual in observations
                         if abs(residual) > self.sigma}
        if hard:
            cause = "confirm_failed" if failed else "hard_fault"
        elif tick % self.plan_ticks == 0:
            cause = "periodic"
        elif (time_reached(now, self._last_decision + self.cooldown_s)
              and any(streak >= self.persistence for streak in self._streaks.values())):
            cause = "soft_deviation"
        else:
            return None
        self._last_decision = now
        self._streaks.clear()
        return cause
