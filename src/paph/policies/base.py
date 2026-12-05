"""Stable comparison catalog and selector construction."""
from __future__ import annotations

from dataclasses import dataclass

from paph.config import SelectorConfig
from paph.simulation.types import Selector


@dataclass(frozen=True, slots=True)
class PolicyInfo:
    id: str
    label: str
    needs_calibration: bool = False


POLICIES = (
    PolicyInfo("strongest_signal", "最高仰角（信号代理）"),
    PolicyInfo("max_visible", "最长剩余可见时间"),
    PolicyInfo("weighted_myopic", "当前加权代价"),
    PolicyInfo("paph_independent", "独立滚动规划"),
    PolicyInfo("coordinated_nominal", "点预测协同规划"),
    PolicyInfo("risk_aware_mpc", "风险感知协同规划", needs_calibration=True),
)
POLICY_IDS = tuple(p.id for p in POLICIES)


def build_selector(policy_id: str, cfg: SelectorConfig) -> Selector:
    if policy_id in ("strongest_signal", "max_visible", "weighted_myopic"):
        from paph.policies.greedy import GreedySelector

        return GreedySelector(cfg, policy_id)
    if policy_id == "paph_independent":
        from paph.planning.independent import IndependentPlanner

        return IndependentPlanner(cfg)
    if policy_id in ("coordinated_nominal", "risk_aware_mpc"):
        from paph.policies.predictive import CoordinatedSelector

        return CoordinatedSelector(cfg, risk=policy_id == "risk_aware_mpc")
    raise ValueError(f"Unknown policy: {policy_id}")
