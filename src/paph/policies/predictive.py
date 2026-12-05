"""Adapters from a finite joint plan to its first executable decision."""
from __future__ import annotations

from dataclasses import replace

from paph.config import SelectorConfig
from paph.planning.coordinated import CoordinatedPlanner
from paph.planning.paths import rank_backups
from paph.simulation.types import DecisionSnapshot, ForecastView, ProposalBatch


class CoordinatedSelector:
    def __init__(self, cfg: SelectorConfig, *, risk: bool):
        self.planner = CoordinatedPlanner(cfg, risk=risk)
        self.requires_joint_samples = risk

    def propose(self, snapshot: DecisionSnapshot, forecast: ForecastView) -> ProposalBatch:
        plan = self.planner.solve(snapshot, forecast)
        proposals = []
        for uid, path in sorted(plan.chosen.items()):
            proposal = path.proposal
            if proposal.action == "connect":
                proposal = replace(proposal, alternatives=rank_backups(path, plan.candidates[uid]))
            proposals.append(proposal)
        return ProposalBatch(tuple(proposals), plan.diagnostics, plan.timing_ms)
