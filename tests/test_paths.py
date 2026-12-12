from dataclasses import replace

import numpy as np
import pytest

from paph.config import scenario_config
from paph.environment.orbit import build_geometry
from paph.environment.scenario import PhysicalFrame
from paph.planning.independent import IndependentPlanner
from paph.planning.paths import CandidatePath, generate_paths, rank_backups
from paph.simulation.types import DecisionSnapshot, ForecastView, Link, Proposal, QueueBatch, TerminalView


A = Link('LEO-P00-S00', 'GW-North')
B = Link('LEO-P00-S01', 'GW-East')
A_EAST = Link(A.sat_id, B.gateway_id)


def _case(*, active=None, pending=None, confirm=None, tick=0, users=1, step=0.5,
          mode='mbb', hit=0.035, normal=0.0):
    cfg = scenario_config('tiny', terminal_count=users, overrides={
        'horizon_steps': 3, 'dt_plan': step,
        'execution': {'confirm_delay_s': 0.3, 'mode': mode, 'bbm_hit_s': 0.7, 'mbb_hit_s': hit},
    })
    geometry = build_geometry(cfg)
    absolute = float(geometry.times_s[tick])
    step_ticks = round(step / cfg.dt_sim)
    rows = cfg.horizon_steps * step_ticks
    ns, nw, ng = len(geometry.sat_ids), len(geometry.site_ids), len(geometry.gateway_ids)
    loads = np.zeros((rows, ns))
    rates = np.full((rows, nw, ns), 1000.0)
    feeder = np.isfinite(geometry.feeder_delay_ms[tick:tick + rows])
    cap = np.full(ng, 1000.0)
    frame = PhysicalFrame(tick, absolute, geometry, np.zeros(len(geometry.full_sat_ids)), np.zeros(nw),
                          np.zeros(len(geometry.full_sat_ids), dtype=bool), np.zeros(ng, dtype=bool), cap, rates[0])
    terminals = tuple(TerminalView(
        terminal.id, terminal.site_id, active if i == 0 else None, pending if i == 0 else None,
        confirm if i == 0 else None, 0.0, 0.0, active if i == 0 else None,
        80.0 + normal, 80.0, normal, (QueueBatch(absolute, absolute + 0.5, 40.0),),
        (QueueBatch(absolute, absolute + 2, normal / 2),) if normal else (), 40.0, normal / 2, 0.0, 0.0,
    ) for i, terminal in enumerate(cfg.terminals))
    snapshot = DecisionSnapshot(tick, absolute, tick, terminals, frame, {}, {}, {}, {})
    forecast = ForecastView(tick, cfg.horizon_steps, step_ticks, geometry, loads, rates, feeder, cap)
    return cfg.selector_config(), snapshot, forecast


def _paths(snapshot, forecast, cfg, **options):
    return generate_paths(snapshot, forecast, cfg, **options)[snapshot.terminals[0].id]


def test_single_user_full_decision_is_a_shared_dp_column():
    cfg, snapshot, forecast = _case(active=A, normal=50.0)
    columns = _paths(snapshot, forecast, cfg, risk=False)
    result, = IndependentPlanner(cfg).propose(snapshot, forecast).proposals
    assert result.action == 'hold' and result.target == A
    matching, = [p for p in columns if p.proposal == result]
    assert matching.sequence == (A, A, A)
    assert matching.critical_fraction == pytest.approx(1)
    assert matching.normal_fraction == pytest.approx(1)
    assert any(p.proposal.target == A and p.proposal.requested_rate_bps == 80 and p.normal_fraction == 0
               for p in columns)
    assert {A, A_EAST, B} <= {p.proposal.target for p in columns}


def test_tail_outage_does_not_force_immediate_detachment():
    cfg, snapshot, forecast = _case(active=A)
    forecast.rate_bps[1:] = 0
    view = replace(snapshot.terminals[0], dwell_until_s=10.0)
    snapshot = replace(snapshot, terminals=(view,))
    paths = _paths(snapshot, forecast, cfg, risk=False)
    hold = next(p for p in paths if p.proposal.action == 'hold')
    assert hold.sequence == (A, None, None)
    assert hold.critical_fraction == pytest.approx(1 / 3)
    assert IndependentPlanner(cfg).propose(snapshot, forecast).proposals[0].action == 'hold'


@pytest.mark.parametrize('midlayer_outage', [False, True])
def test_shared_service_tail_keeps_each_dwell_unless_the_radio_fails(midlayer_outage):
    cfg, snapshot, forecast = _case(active=A, users=2, step=1.5, normal=50.0)
    first, other = snapshot.terminals
    early = replace(first, dwell_until_s=1.25)
    late = replace(first, id=other.id, dwell_until_s=1.75)
    sat_a, sat_b = (forecast.geometry.sat_index[link.sat_id] for link in (A, B))
    gw_a, gw_b = (forecast.geometry.gateway_index[link.gateway_id] for link in (A, B))
    forecast.feeder_up[:] = False
    forecast.feeder_up[:, sat_a, gw_a] = True
    forecast.feeder_up[1:, sat_b, gw_b] = True
    forecast.rate_bps[..., sat_a] = 80.0
    if midlayer_outage:
        forecast.rate_bps[1, :, sat_a] = 0.0  # Up again before the 1.5 s decision.

    paths = generate_paths(replace(snapshot, terminals=(early, late)), forecast, cfg)

    def can_move(ue):
        return any(p.sequence[:2] == (A, B) and p.proposal.requested_rate_bps == 130 for p in paths[ue.id])

    assert can_move(early)
    assert can_move(late) == midlayer_outage
    if midlayer_outage:
        hold = next(p for p in paths[late.id] if p.actions == ('hold',) * 3)
        assert hold.sequence == (A, None, None)
        assert all(not s.airtime for s in hold.segments if s.start_s >= 0.5)


def test_initial_outage_can_recover_without_a_false_current_association():
    cfg, snapshot, forecast = _case()
    forecast.rate_bps[0] = 0
    paths = _paths(snapshot, forecast, cfg, risk=False)
    recovery, = [p for p in paths if any(s is not None for s in p.sequence)]
    assert recovery.proposal.action == 'detach' and recovery.proposal.target is None
    assert recovery.sequence[0] is None and recovery.critical_fraction > 0
    assert all(s.critical_bits == 0 for s in recovery.segments if s.start_s < 0.8)
    assert any(p.sequence == (None,) * forecast.horizon_steps for p in paths)


def test_existing_cross_layer_reservation_remains_overbudget_until_cancelled():
    cfg, snapshot, forecast = _case(active=A, pending=B, confirm=0.8)
    budget_load = forecast.load.copy()
    sat = forecast.geometry.sat_index[B.sat_id]
    budget_load[0, sat] = 0.95
    forecast = replace(forecast, budget_load=budget_load)
    columns = _paths(snapshot, forecast, cfg)
    keep = next(p for p in columns if p.actions[:2] == ('hold', 'hold'))
    assert keep.proposal.target == B
    assert keep.segments[0].airtime[B.sat_id] == pytest.approx(0.08)
    assert keep.segments[0].airtime[B.sat_id] > 1 - budget_load[0, sat]
    prepared = next(s for s in keep.segments if s.start_s == 0.5)
    assert prepared.end_s == pytest.approx(0.8)
    assert prepared.airtime == {A.sat_id: pytest.approx(0.08), B.sat_id: pytest.approx(0.08)}
    assert prepared.radio_requests == ((snapshot.terminals[0].site_id, B.sat_id, 80.0),
                                       (snapshot.terminals[0].site_id, A.sat_id, 80.0))
    interrupted = next(s for s in keep.segments if s.start_s == pytest.approx(0.8))
    assert interrupted.end_s == pytest.approx(0.835)
    assert interrupted.airtime == {}
    assert keep.switch_count == 1
    detach = next(p for p in columns if p.sequence == (None, None, None))
    assert detach.proposal.action == 'detach' and detach.critical_fraction == 0
    assert not detach.segments


def test_same_satellite_gateway_prepare_does_not_reserve_second_radio():
    cfg, snapshot, forecast = _case(active=A, pending=A_EAST, confirm=0.3)
    keep = next(p for p in _paths(snapshot, forecast, cfg) if p.proposal.action == 'hold')
    prepare = keep.segments[0]
    assert prepare.end_s == pytest.approx(0.3)
    assert prepare.airtime == {A.sat_id: pytest.approx(0.08)}
    assert prepare.gateway_bps == {A.gateway_id: 80, A_EAST.gateway_id: 80}
    assert prepare.radio_requests == ((snapshot.terminals[0].site_id, A.sat_id, 80.0),)
    assert keep.switch_count == 1


def test_bbm_interruption_is_not_truncated_at_microstep():
    cfg, snapshot, forecast = _case(active=A, mode='bbm')
    switch = next(p for p in _paths(snapshot, forecast, cfg) if p.proposal.target == B)
    first, confirm, next_tick = switch.segments[:3]
    assert first.end_s == pytest.approx(0.3)
    assert first.airtime == {B.sat_id: pytest.approx(0.08)}
    assert first.critical_bits == 0
    assert confirm.end_s == pytest.approx(0.5) and confirm.airtime == {}
    assert next_tick.end_s == pytest.approx(0.7) and next_tick.critical_bits == 0
    assert any(s.start_s == pytest.approx(0.7) and s.critical_bits > 0 for s in switch.segments)


def test_nominal_ignores_sample_paths_and_quantile_budgets():
    cfg, snapshot, forecast = _case()
    rates = forecast.rate_bps.copy()
    rates[:, :, forecast.geometry.sat_index[A.sat_id]] = 0
    sample_rates = np.repeat(rates[None, ...], 4, axis=0)
    forecast = replace(forecast, budget_rate_bps=rates, sample_rate_bps=sample_rates)
    nominal = _paths(snapshot, forecast, cfg, risk=False)
    risk = _paths(snapshot, forecast, cfg)
    assert A in {p.proposal.target for p in nominal}
    assert A not in {p.proposal.target for p in risk}
    assert any(p.critical_fraction > 0 for p in nominal if p.proposal.target == A)


def test_equal_fifo_service_keeps_gateway_delay_and_one_constrained_draw():
    cfg, snapshot, forecast = _case(normal=50.0)
    samples = np.repeat(forecast.rate_bps[None], 3, axis=0)
    samples[1, :, :, forecast.geometry.sat_index[B.sat_id]] = 20.0
    forecast = replace(forecast, horizon_steps=1, sample_rate_bps=samples)
    columns = {p.proposal.target: p for p in _paths(snapshot, forecast, cfg)
               if p.proposal.requested_rate_bps == 130.0}
    north, east, tight = (columns[link] for link in (A, A_EAST, B))
    x, y, z = (next(seg for seg in p.segments if seg.critical_bits) for p in (north, east, tight))
    assert x.critical_bits == y.critical_bits > z.critical_bits
    assert x.airtime == y.airtime
    assert set(x.gateway_bps) == {A.gateway_id} and set(y.gateway_bps) == {A_EAST.gateway_id}
    geom = forecast.geometry
    sat = geom.sat_index[A.sat_id]
    feeder = geom.feeder_delay_ms[0, sat]
    expected = feeder[geom.gateway_index[A.gateway_id]] - feeder[geom.gateway_index[A_EAST.gateway_id]]
    assert expected != 0 and x.delay_ms - y.delay_ms == pytest.approx(expected)
    assert not north.failure_mask.any() and not east.failure_mask.any()
    assert tight.failure_mask.tolist() == [False, True, False]


def test_same_site_and_same_queued_bits_do_not_share_an_earlier_deadline():
    cfg, snapshot, forecast = _case(active=A, normal=50.0, users=2)
    fresh, other = snapshot.terminals
    old = replace(fresh, id=other.id, critical_queue=(QueueBatch(-0.4, 0.1, 40.0),))
    paths = generate_paths(replace(snapshot, terminals=(fresh, old)), replace(forecast, horizon_steps=1), cfg)

    def served(uid):
        hold = next(p for p in paths[uid] if p.proposal.action == 'hold' and p.proposal.requested_rate_bps == 130)
        return sum(s.critical_bits for s in hold.segments)

    assert served(fresh.id) == 40.0
    assert served(old.id) == pytest.approx(130 * 0.1)


def test_critical_only_rollouts_share_service_but_keep_each_ues_demand_and_expiry():
    cfg, snapshot, forecast = _case(active=A, normal=50.0, users=2)
    first, second = snapshot.terminals
    other = replace(first, id=second.id, normal_bps=100.0, generated_normal_bits=50.0,
                    normal_queue=(QueueBatch(0.0, 2.0, 50.0),))

    def holds(ue):
        paths = generate_paths(replace(snapshot, terminals=(first, ue)), forecast, cfg)
        return tuple(next(p for p in cols if p.actions[0] == 'hold' and p.proposal.requested_rate_bps == 80)
                     for cols in paths.values())

    a, b = holds(other)
    assert a.segments is b.segments
    assert a.proposal.ue_id != b.proposal.ue_id
    assert a.satisfaction > b.satisfaction
    assert a.normal_fraction == b.normal_fraction == 0

    # A pending ordinary batch expiring inside the first step splits even
    # a critical-only service interval, which affects its delay accounting.
    a, b = holds(replace(other, normal_queue=(QueueBatch(-1.875, 0.125, 50.0),)))
    assert a.segments[0].end_s == 0.5
    assert b.segments[0].end_s == 0.125


def test_distinct_normal_rates_cannot_share_a_different_critical_only_menu():
    cfg, snapshot, forecast = _case(normal=20.0, users=2, step=1.0)
    cfg = cfg.model_copy(update={'candidate_limit': 1})
    low, second = snapshot.terminals
    high = replace(low, id=second.id, normal_bps=600.0, requested_rate_bps=680.0)
    geom = forecast.geometry
    a, b = geom.sat_index[A.sat_id], geom.sat_index[B.sat_id]
    rates, feeder = forecast.rate_bps.copy(), forecast.feeder_up.copy()
    feeder[0, b] = False
    rates[1] = 0  # Both lose their first satellite before layer 1; no retained outlet.
    draws = np.repeat(rates[None], 3, axis=0)
    draws[:, 2:, :, a] = 125.0  # Only the smaller full request fits on A in these draws.
    forecast = replace(forecast, rate_bps=rates, feeder_up=feeder, sample_rate_bps=draws)
    paths = generate_paths(replace(snapshot, terminals=(low, high)), forecast, cfg)

    def next_sat(uid):
        path = next(p for p in paths[uid] if p.proposal.target == A and p.proposal.requested_rate_bps == 80)
        return path.sequence[1].sat_id

    assert next_sat(low.id) == A.sat_id
    assert next_sat(high.id) == B.sat_id


def test_same_site_with_distinct_critical_floors_books_distinct_reservations():
    cfg, snapshot, forecast = _case(normal=50.0, users=2)
    low, second = snapshot.terminals
    high = replace(low, id=second.id, critical_bps=160.0, requested_rate_bps=210.0)
    paths = generate_paths(replace(snapshot, terminals=(low, high)), forecast, cfg)
    for ue in (low, high):
        first = next(p.segments[0] for p in paths[ue.id] if p.proposal.target == B)
        assert first.gateway_bps == {B.gateway_id: ue.critical_bps}


def test_overlap_disabled_does_not_erase_the_first_attachment_reservation():
    cfg, snapshot, forecast = _case(active=A, normal=50.0, users=2)
    cfg = cfg.model_copy(update={'planning': cfg.planning.model_copy(update={'model_mbb_overlap': False})})
    connected, other = snapshot.terminals
    interrupted = replace(connected, interrupted_until_s=0.2)
    new = replace(other, site_id=connected.site_id)
    paths = generate_paths(replace(snapshot, terminals=(interrupted, new)), forecast, cfg)

    def preparing(uid):
        return next(p.segments[0] for p in paths[uid] if p.proposal.target == B and p.proposal.requested_rate_bps == 130)

    assert preparing(interrupted.id).gateway_bps == {}
    assert preparing(new.id).gateway_bps == {B.gateway_id: 80.0}


def test_absolute_prior_tail_does_not_repeat_the_executed_first_action():
    cfg, snapshot, forecast = _case(tick=2, step=1.0)
    ue = snapshot.terminals[0]
    prior = CandidatePath(Proposal(ue.id, 'connect', B, 80.0, (), 0), (B, None, A), (),
                          0, 0, 0, 0, np.zeros(0, dtype=bool), start_tick=0, step_ticks=2,
                          actions=('connect', 'detach', 'connect'))
    paths = _paths(snapshot, forecast, cfg, risk=False, previous={ue.id: prior})
    tail, = [p for p in paths if p.proposal.action == 'detach' and p.sequence[1] == A]
    assert tail.proposal.valid_tick == 2
    assert all(not s.airtime and not s.gateway_bps for s in tail.segments if s.start_s < 2.0)
    assert any(s.critical_bits > 0 for s in tail.segments if s.start_s >= 2.0)
    off_grid = _paths(snapshot, forecast, cfg, risk=False, previous={ue.id: replace(prior, start_tick=1)})
    assert all(p.sequence[1] is None for p in off_grid if p.proposal.action == 'detach')


def test_backups_use_shared_failures_then_marginal_rate():
    def path(link, mask, cost):
        return CandidatePath(Proposal('UE-001', 'connect', link, 80.0, (), 0), (link,), (),
                             0, 0, 0, cost, np.asarray(mask, dtype=bool))

    primary = path(A, [1, 1, 0, 0], 1.0)
    common = path(A_EAST, [1, 1, 0, 0], 0.1)
    diverse = path(B, [0, 0, 1, 1], 0.2)
    assert rank_backups(primary, [common, diverse]) == (B, A_EAST)
    assert rank_backups(path(A, [0, 0, 0, 0], 1.0), [common, diverse]) == (A_EAST, B)
