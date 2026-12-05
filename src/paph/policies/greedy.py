"""Selection rules using only the current telemetry and public orbit geometry."""
from __future__ import annotations

from typing import Literal

from paph.config import SelectorConfig
from paph.planning.paths import compute_ahp_weights
from paph.simulation.types import DecisionSnapshot, ForecastView, Link, Proposal, ProposalBatch, TerminalView

GreedyId = Literal["strongest_signal", "max_visible", "weighted_myopic"]


def _proposal(user: TerminalView, links: tuple[Link, ...], tick: int) -> Proposal:
    limit = user.critical_bps + user.normal_bps
    if not links:
        return Proposal(user.id, "detach", None, 0.0, (), tick)
    first, *rest = links
    if first == user.active and user.pending is None:
        return Proposal(user.id, "hold", None, limit, tuple(rest), tick)
    return Proposal(user.id, "connect", first, limit, tuple(rest), tick)


class GreedySelector:
    def __init__(self, cfg: SelectorConfig, policy_id: GreedyId):
        self.cfg = cfg
        self.policy_id = policy_id
        self.weights = compute_ahp_weights(cfg.planning.ahp_pairwise)[0] if policy_id == "weighted_myopic" else None

    def propose(self, snapshot: DecisionSnapshot, forecast: ForecastView) -> ProposalBatch:
        frame = snapshot.frame
        geometry = frame.geometry
        by_site: dict[str, tuple[Link, ...]] = {}
        proposals = []
        for user in snapshot.terminals:
            site_id = user.site_id
            if site_id not in by_site:
                by_site[site_id] = tuple(link for link in frame.ordered_links(site_id)
                                         if frame.gateway_capacity(link.gateway_id) > 0
                                         and frame.sat_airtime_fraction(link.sat_id) > 0)
            candidates = by_site[site_id]
            if not candidates:
                proposals.append(_proposal(user, (), snapshot.tick))
                continue
            site_index = geometry.site_index[site_id]
            if self.policy_id == "weighted_myopic":
                ranked = tuple(sorted(candidates, key=lambda link: (self._cost(snapshot, user, link), link)))
            else:
                if self.policy_id == "strongest_signal":
                    metric = geometry.elevation_deg[snapshot.tick, site_index]
                else:
                    metric = geometry.rem_vis_s[snapshot.tick, site_index]

                def value(link: Link):
                    return float(metric[geometry.sat_index[link.sat_id]])

                ordered = sorted(candidates, key=lambda link: (-value(link), link.sat_id))
                head_sat = ordered[0].sat_id
                active = user.active
                if active is not None and any(link.sat_id == active.sat_id for link in candidates):
                    keep = (value(ordered[0]) <= value(active) + 1.5 if self.policy_id == "strongest_signal"
                            else value(active) > self.cfg.dt_plan)
                    if keep:
                        head_sat = active.sat_id
                # The input order within a satellite is one-way delay then gateway ID.
                ranked = tuple(link for link in ordered if link.sat_id == head_sat) + tuple(
                    link for link in ordered if link.sat_id != head_sat)
            proposals.append(_proposal(user, ranked, snapshot.tick))
        return ProposalBatch(tuple(proposals))

    def _cost(self, snapshot: DecisionSnapshot, user: TerminalView, link: Link) -> float:
        frame = snapshot.frame
        delay = min(frame.delay_ms(user.site_id, link) / 90.0, 1.0)
        change = float(user.active is not None and user.active != link)
        available = frame.rate(user.site_id, link) * frame.sat_airtime_fraction(link.sat_id)
        airtime = min((user.critical_bps + user.normal_bps) / available, 1.0)
        risk = float(min(available, frame.gateway_capacity(link.gateway_id)) < user.critical_bps)
        a, b, c, d = self.weights
        return float(a * delay + b * change + c * airtime + d * risk)
