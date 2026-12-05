"""Independent per-terminal rolling PAPH with geometric and soft risk margins."""
from __future__ import annotations

from dataclasses import replace
from time import perf_counter

import numpy as np

from paph.config import SelectorConfig
from paph.planning.paths import _GraphPool, _State, _Window, rank_backups
from paph.simulation.types import DecisionSnapshot, ForecastView, ProposalBatch


class IndependentPlanner:
    """Plan against observed commitments; do not coordinate tentative migrations."""

    def __init__(self, cfg: SelectorConfig) -> None:
        self.cfg = cfg

    def propose(self, snapshot: DecisionSnapshot, forecast: ForecastView) -> ProposalBatch:
        started = perf_counter()
        window = _Window(snapshot, forecast, self.cfg, risk=True, conservative=False)
        total_air, total_gw, own = window.committed()
        has_commitments = np.any(total_air) or np.any(total_gw)
        pool = _GraphPool(window, margins=True, commitments=(total_air, total_gw, own) if has_commitments else None)
        proposals = []
        for ue in sorted(snapshot.terminals, key=lambda terminal: terminal.id):
            graph = pool.for_terminal(ue)
            state = _State.from_terminal(ue)
            settled, _ = graph.model._settle(0, snapshot.time_s, state)
            requested = ue.critical_bps + ue.normal_bps
            programs = [graph.after(0, state, settled, choice, requested) for choice in graph.options(0, settled)
                        if (target := graph.model._link(settled, choice)) is None
                        or graph.model._has_resource(0, target, point=True)]
            best = min(programs)
            primary = graph.column(ue, state, best.choices, requested)
            proposal = primary.proposal
            if proposal.action == 'connect':
                alternatives = (graph.column(ue, state, program.choices, requested) for program in programs
                                if program is not best and program.choices[0] is not None)
                proposal = replace(proposal, alternatives=rank_backups(primary, alternatives))
            proposals.append(proposal)
        return ProposalBatch(tuple(proposals), {'ahp_consistency_ratio': window.ahp_cr},
                             {'path_generation_ms': (perf_counter() - started) * 1e3})
