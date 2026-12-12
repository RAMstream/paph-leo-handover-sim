from dataclasses import replace

import numpy as np
import pytest

from paph.config import scenario_config
from paph.environment.scenario import build_world
from paph.planning.predictor import RollingPredictor
from paph.simulation.engine import SimulationCancelled, _Runtime, run_simulation
from paph.simulation.types import Link, Proposal, ProposalBatch


A = Link("LEO-P00-S00", "GW-North")
B = Link("LEO-P00-S00", "GW-East")


class FixedRoutes:
    def __init__(self, routes):
        self.routes = routes

    def propose(self, snapshot, forecast):
        return ProposalBatch(tuple(Proposal(u.id, "connect", self.routes[u.id], u.critical_bps + u.normal_bps,
                                            (), snapshot.tick) for u in snapshot.terminals))


def _fixture(**overrides):
    cfg = scenario_config("tiny", overrides={"duration_s": 4.0, **overrides})
    world = build_world(cfg)
    return cfg, replace(world, background_load=np.zeros_like(world.background_load),
                        site_attenuation_db=np.zeros_like(world.site_attenuation_db),
                        satellite_fault=np.zeros_like(world.satellite_fault),
                        gateway_fault=np.zeros_like(world.gateway_fault))


def test_observe_every_microstep_but_only_snapshot_decisions(monkeypatch):
    cfg, world = _fixture(duration_s=20.0)
    observed, snapshots = [], []
    observe, snapshot = RollingPredictor.observe_frame, _Runtime._snapshot

    def record_observation(self, frame, decision_index, associations):
        observed.append((frame.tick, decision_index))
        return observe(self, frame, decision_index, associations)

    def record_snapshot(self, frame, rates, floors):
        snapshots.append(frame.tick)
        return snapshot(self, frame, rates, floors)

    monkeypatch.setattr(RollingPredictor, "observe_frame", record_observation)
    monkeypatch.setattr(_Runtime, "_snapshot", record_snapshot)
    result = run_simulation(FixedRoutes(dict.fromkeys(world.terminal_ids, A)), world, cfg)
    decisions = [event["tick"] for event in result.events if event["type"] == "decision"]
    ticks = range(round(cfg.duration_s / cfg.dt_sim))
    assert 1 < len(decisions) < len(ticks)
    assert snapshots == decisions
    assert observed == [(tick, sum(d < tick for d in decisions)) for tick in ticks]


def test_shared_gateway_caps_service_across_sites():
    cfg, world = _fixture()
    # Enough critical capacity for both UEs, but not their ordinary demand.
    capacity = 150_000.0
    world = replace(world, gateway_capacity_bps=np.full_like(world.gateway_capacity_bps, capacity))
    both_a = FixedRoutes(dict.fromkeys(world.terminal_ids, A))
    result = run_simulation(both_a, world, cfg)
    tr = result.trace
    assert np.count_nonzero(tr.delivered_bits.sum(axis=(0, 2))) == 2
    assert 0 < result.summary["goodput_bps"] < capacity
    assert (tr.gateway_used_bits + tr.gateway_reserved_bits <= tr.gateway_budget_bits + 1e-7).all()
    assert (tr.sat_used_s + tr.sat_reserved_s <= tr.sat_budget_s + 1e-9).all()
    assert tr.sat_used_s.max() < 0.25
    assert result.summary["constraint_violation_count"] == 0


def test_two_outlets_on_one_satellite_are_distinct_resources():
    cfg, world = _fixture()
    world = replace(world, gateway_capacity_bps=np.full_like(world.gateway_capacity_bps, 64_000.0))
    result = run_simulation(FixedRoutes(dict(zip(world.terminal_ids, (A, B)))), world, cfg)
    assert (result.trace.delivered_bits[:, :, 0].sum(axis=0) > 0).all()
    assert result.trace.gateway_used_bits.sum(axis=0).min() > 0
    assert result.summary["capacity_rejection_count"] == result.summary["constraint_violation_count"] == 0


@pytest.mark.parametrize("failure", ["satellite_fault", "gateway_fault", "gateway_capacity_bps", "visibility"])
def test_outside_physical_or_capacity_limits_never_delivers(failure):
    cfg, world = _fixture(duration_s=20.0 if failure == "visibility" else 4.0)
    if failure != "visibility":
        original = getattr(world, failure)
        replacement = np.ones_like(original) if "fault" in failure else np.zeros_like(original)
        world = replace(world, **{failure: replacement})
    result = run_simulation(FixedRoutes(dict.fromkeys(world.terminal_ids, A)), world, cfg)
    trace = result.trace
    cut = ((trace.start_s >= 12.0) & (trace.end_s <= 14.0)) if failure == "visibility" else slice(None)
    assert trace.delivered_bits[cut].sum() == 0
    assert (trace.active_sat[cut] == -1).all()
    assert result.summary["constraint_violation_count"] == 0
    if failure != "visibility":
        assert result.summary["jain"] is result.summary["p95_one_way_delay_ms"] is None


def test_arrival_bit_totals_are_resolution_independent_and_conserved():
    runs = []
    for dt in (0.5, 0.25):
        cfg, world = _fixture(dt_sim=dt)
        world = replace(world, gateway_capacity_bps=np.zeros_like(world.gateway_capacity_bps))
        result = run_simulation(FixedRoutes(dict.fromkeys(world.terminal_ids, A)), world, cfg)
        tr = result.trace
        np.testing.assert_allclose(tr.generated_bits.sum(axis=0), tr.dropped_bits.sum(axis=0) + tr.pending_bits)
        assert tr.pending_bits[:, 1].sum() > 0
        runs.append(tr.generated_bits.sum(axis=0))
    np.testing.assert_allclose(runs[0], runs[1])


def test_input_order_and_identical_proposals_produce_identical_execution():
    cfg, original = _fixture()
    reversed_terminals = list(reversed(cfg.model_dump(mode="json")["terminals"]))
    flipped_cfg, flipped = _fixture(terminals=reversed_terminals)
    routes = dict(zip(original.terminal_ids, (A, B)))
    a = run_simulation(FixedRoutes(routes), original, cfg)
    b = run_simulation(FixedRoutes(dict(reversed(list(routes.items())))), flipped, flipped_cfg)
    assert a.events == b.events
    assert a.summary == b.summary
    for key, value in a.trace.arrays().items():
        np.testing.assert_array_equal(value, b.trace.arrays()[key])


def test_cancellation_observed_between_ticks():
    cfg, world = _fixture()
    progress = []
    with pytest.raises(SimulationCancelled):
        run_simulation(FixedRoutes(dict.fromkeys(world.terminal_ids, A)), world, cfg,
                       progress=progress.append, cancelled=lambda: progress[-1].tick == 2)
    assert [p.tick for p in progress] == [0, 1, 2]


def test_confirmation_and_bbm_interruption_split_service_at_absolute_time():
    cfg, world = _fixture(dt_plan=0.5, execution={"mode": "bbm", "confirm_delay_s": 0.3,
                                                "bbm_hit_s": 0.7, "dwell_s": 0.0})
    target = Link("LEO-P00-S01", "GW-East")

    class SwitchAtOneSecond:
        def propose(self, snapshot, forecast):
            proposals = []
            for user in snapshot.terminals:
                first = user.id == "UE-001"
                link = (target if snapshot.time_s >= 1.0 else A) if first else B
                proposals.append(Proposal(user.id, "connect", link, user.critical_bps,
                                          (), snapshot.tick))
            return ProposalBatch(tuple(proposals))

    result = run_simulation(SwitchAtOneSecond(), world, cfg)
    tr = result.trace
    inside = (tr.start_s >= 1.0) & (tr.end_s <= 1.7)
    assert np.any(inside)
    assert tr.delivered_bits[inside, 0, 0].sum() == 0
    at_resume = np.flatnonzero(np.isclose(tr.start_s, 1.7))
    assert len(at_resume) == 1 and tr.delivered_bits[at_resume[0], 0, 0] > 0
    switches = [event for event in result.events if event["type"] == "satellite_switch"]
    assert len(switches) == 1
    assert switches[0]["time_s"] == pytest.approx(1.3)
    assert result.summary["constraint_violation_count"] == 0
