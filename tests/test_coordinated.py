from dataclasses import replace
from itertools import product

import numpy as np
import pytest
from scipy.optimize import OptimizeResult

from paph.config import scenario_config
from paph.environment.scenario import build_world
from paph.planning import coordinated
from paph.planning.coordinated import CoordinatedPlanner, solve_columns
from paph.planning.paths import CandidatePath, PathSegment
from paph.simulation.types import DecisionSnapshot, ForecastView, Link, Proposal, TerminalView


def _fixture(**overrides):
    cfg = scenario_config('tiny', overrides={'duration_s': 4.0, 'dt_plan': 0.5, **overrides})
    world = build_world(cfg)
    geometry = world.geometry
    tick, step_ticks = 2, round(cfg.dt_plan / cfg.dt_sim)
    frame = world.frame(tick)
    terminals = tuple(
        TerminalView(id=u.id, site_id=u.site_id, active=None, pending=None, confirm_at_s=None,
                     dwell_until_s=0.0, interrupted_until_s=0.0, pending_origin=None,
                     requested_rate_bps=0.0, critical_bps=64_000.0, normal_bps=1_000_000.0,
                     critical_queue=(), normal_queue=(), generated_critical_bits=100.0,
                     generated_normal_bits=0.0, delivered_critical_bits=95.0, delivered_normal_bits=0.0)
        for u in cfg.terminals
    )
    snapshot = DecisionSnapshot(tick, frame.time_s, 0, terminals, frame, {}, {}, {}, {})
    rows = cfg.horizon_steps * step_ticks
    ns, ng, nu = len(geometry.sat_ids), len(geometry.gateway_ids), len(geometry.site_ids)
    forecast = ForecastView(tick, cfg.horizon_steps, step_ticks, geometry, np.full((rows, ns), 0.2),
                            np.full((rows, nu, ns), 1_000_000.0), np.ones((rows, ns, ng), dtype=bool),
                            np.full(ng, 100_000.0))
    a = Link(geometry.sat_ids[0], geometry.gateway_ids[0])
    b = Link(geometry.sat_ids[1], geometry.gateway_ids[1])
    return cfg.selector_config(), snapshot, forecast, a, b


def _column(snapshot, user, link=None, *, segments=None, action=None, airtime=0.6, bps=64_000.0,
            critical=1.0, normal=0.0, q=0.5, cost=0.0, seq=None, full=False, samples=0):
    if action is None:
        action = 'detach' if link is None else 'connect'
    if segments is None:
        segments = () if link is None else (
            PathSegment(snapshot.time_s, snapshot.time_s + 1.0, {link.sat_id: airtime},
                        {link.gateway_id: bps}, ((user.site_id, link.sat_id, bps),)),
        )
    if action == 'detach' and not segments:
        critical = normal = q = 0.0
        cost = 1.0
    proposal = Proposal(user.id, action, link, bps + (user.normal_bps if full else 0.0) if link else 0.0,
                        (), snapshot.tick)
    sequence = seq if seq is not None else (link, link)
    return CandidatePath(proposal=proposal, sequence=sequence, segments=segments,
                         critical_fraction=critical, normal_fraction=normal, satisfaction=q,
                         cost=cost, failure_mask=np.zeros(samples, dtype=bool))


def _scores(choice, users):
    return (sum(p.critical_fraction for p in choice), min(p.satisfaction for p in choice),
            sum(0.05 * p.cost - (1 + u.service_debt) * p.normal_fraction
                for p, u in zip(choice, users, strict=True)))


def _oracle(snapshot, forecast, columns):
    users = snapshot.terminals
    geom = forecast.geometry
    ticks = range(snapshot.tick, snapshot.tick + forecast.horizon_steps * forecast.step_ticks + 1)
    microsteps = geom.times_s[list(ticks)]
    feasible = []
    for choice in product(*(columns[u.id] for u in users)):
        segments = [seg for path in choice for seg in path.segments]
        edges = sorted(set(microsteps) | {t for seg in segments for t in (seg.start_s, seg.end_s)})
        for left, right in zip(edges, edges[1:]):
            time_s = (left + right) / 2
            row = np.searchsorted(microsteps, time_s, side='right') - 1 + snapshot.tick - forecast.start_tick
            active = [seg for seg in segments if seg.start_s <= time_s < seg.end_s]
            if any(sum(seg.airtime.get(sat, 0.0) for seg in active) > 1 - forecast.load[row, i] + 1e-12
                   for i, sat in enumerate(geom.sat_ids)):
                break
            if any(sum(seg.gateway_bps.get(gw, 0.0) for seg in active) > forecast.gateway_bps[i] + 1e-12
                   for i, gw in enumerate(geom.gateway_ids)):
                break
        else:
            feasible.append(_scores(choice, users))
    critical = max(score[0] for score in feasible)
    tied_critical = [score for score in feasible if score[0] >= critical - 1e-7]
    fairness = max(score[1] for score in tied_critical)
    return min((score for score in tied_critical if score[1] >= fairness - 1e-7), key=lambda score: score[2])


def _competition():
    cfg, snapshot, forecast, a, b = _fixture()
    flexible, constrained = snapshot.terminals
    fake_high_ordinary = _column(snapshot, flexible, b, q=0.4, normal=0.95, full=True)
    fair_route = _column(snapshot, flexible, b, q=0.65, normal=0.55, full=True)
    weaker_fair_route = _column(snapshot, flexible, b, q=0.65, normal=0.3, full=True)
    possible = {
        flexible.id: [_column(snapshot, flexible, a, q=0.8, normal=0.9, full=True), fake_high_ordinary,
                      weaker_fair_route, fair_route, _column(snapshot, flexible)],
        constrained.id: [_column(snapshot, constrained, a, q=0.65), _column(snapshot, constrained)],
    }
    return cfg, snapshot, forecast, possible, fair_route


def test_restricted_milp_matches_exhaustive_three_level_oracle():
    cfg, snapshot, forecast, possible, fair_route = _competition()
    flexible, constrained = snapshot.terminals
    restricted = {**possible, flexible.id: possible[flexible.id][:3] + possible[flexible.id][4:]}
    plan = solve_columns(snapshot, forecast, cfg, restricted)
    chosen = tuple(plan.chosen[u.id] for u in snapshot.terminals)
    score = _scores(chosen, snapshot.terminals)
    assert score == pytest.approx(_oracle(snapshot, forecast, restricted))
    assert chosen[0].proposal.target.sat_id != chosen[1].proposal.target.sat_id
    assert plan.chosen[constrained.id].proposal.target == possible[constrained.id][0].proposal.target
    unrestricted = _oracle(snapshot, forecast, possible)
    assert score[:2] == pytest.approx(unrestricted[:2])
    assert score[2] - unrestricted[2] == pytest.approx(fair_route.normal_fraction - chosen[0].normal_fraction)
    assert score[2] > unrestricted[2]  # Optimal over the retained columns, not the full graph.
    assert plan.diagnostics['restricted_lexicographic_optimal']
    assert [stage['objective'] for stage in plan.diagnostics['stages']] == pytest.approx(score)


def test_two_outlets_on_one_satellite_can_each_serve_a_terminal():
    cfg, snapshot, forecast, a, b = _fixture()
    other_outlet = Link(a.sat_id, b.gateway_id)
    flexible, constrained = snapshot.terminals
    columns = {
        flexible.id: [_column(snapshot, flexible, a, airtime=0.3),
                      _column(snapshot, flexible, other_outlet, airtime=0.3, cost=0.5), _column(snapshot, flexible)],
        constrained.id: [_column(snapshot, constrained, a, airtime=0.3), _column(snapshot, constrained)],
    }
    plan = solve_columns(snapshot, forecast, cfg, columns)
    assert plan.chosen[flexible.id].proposal.target == other_outlet
    assert plan.chosen[constrained.id].proposal.target == a


def test_mbb_swap_rejects_overlap_even_when_new_steady_state_fits():
    cfg, snapshot, forecast, a, b = _fixture()
    forecast = replace(forecast, load=np.full_like(forecast.load, 0.35))
    start, confirm, end = snapshot.time_s, snapshot.time_s + 0.3, snapshot.time_s + 1.0
    both = {a.sat_id: 0.4, b.sat_id: 0.4}
    with_overlap, without_overlap = {}, {}
    for user, old, target in zip(snapshot.terminals, (a, b), (b, a), strict=True):
        hold = _column(snapshot, user, old, action='hold', airtime=0.4, critical=0.8)
        detach = _column(snapshot, user)
        steady = PathSegment(confirm, end, {target.sat_id: 0.4}, {target.gateway_id: 64_000.0}, ())
        prep = PathSegment(start, confirm, both, {old.gateway_id: 64_000.0, target.gateway_id: 64_000.0}, ())
        swap = _column(snapshot, user, target, segments=(prep, steady))
        without_prep = replace(swap, segments=(replace(prep, airtime={old.sat_id: 0.4},
                                                      gateway_bps={old.gateway_id: 64_000.0}), steady))
        with_overlap[user.id] = [swap, hold, detach]
        without_overlap[user.id] = [without_prep, hold, detach]
    rejected = solve_columns(snapshot, forecast, cfg, with_overlap)
    allowed = solve_columns(snapshot, forecast, cfg, without_overlap)
    assert [p.proposal.action for p in rejected.chosen.values()] == ['hold', 'hold']
    assert [p.proposal.action for p in allowed.chosen.values()] == ['connect', 'connect']


def test_conservative_microstep_can_force_detach_without_double_debiting_prior_reservation():
    cfg, snapshot, forecast, a, _ = _fixture()
    user = replace(snapshot.terminals[0], pending=a, confirm_at_s=snapshot.time_s + 0.7)
    snapshot = replace(snapshot, terminals=(user,), pending_airtime={a.sat_id: 0.08})
    point = np.full_like(forecast.load, 0.9)
    conservative = point.copy()
    conservative[1] = 0.95
    forecast = replace(forecast, load=point, budget_load=conservative,
                       sample_load=conservative[None, ...], sample_rate_bps=forecast.rate_bps[None, ...])
    hold = _column(snapshot, user, a, action='hold', airtime=0.08)
    detach = _column(snapshot, user)
    cols = {user.id: [hold, detach]}
    risk = solve_columns(snapshot, forecast, cfg, cols)
    nominal = solve_columns(snapshot, forecast, cfg, cols, risk=False)
    assert risk.chosen[user.id] is detach
    assert risk.diagnostics['restricted_lexicographic_optimal']
    assert nominal.chosen[user.id] is hold
    assert nominal.diagnostics['predicted_joint_capacity_violation_rate'] is None


def test_overlapping_segments_charge_the_same_radio_pool_twice():
    cfg, snapshot, forecast, link, _ = _fixture()
    first, second = snapshot.terminals
    start = snapshot.time_s
    # Either booking fits the 0.8 pool alone, but their shared interval does not.
    early = PathSegment(start, start + 0.75, {link.sat_id: 0.45}, {}, ())
    late = replace(early, start_s=start + 0.25, end_s=start + 1.0)
    overlap = _column(snapshot, first, link, segments=(early, late))
    feasible = replace(overlap, segments=(early,), critical_fraction=0.9)
    columns = {first.id: [overlap, feasible, _column(snapshot, first)],
               second.id: [_column(snapshot, second)]}
    assert solve_columns(snapshot, forecast, cfg, columns).chosen[first.id] is feasible


@pytest.mark.parametrize('stage, invalid', [(2, False), (3, False), (2, True), (3, True)])
def test_failed_later_stage_keeps_verified_prior_incumbent(monkeypatch, stage, invalid):
    cfg, snapshot, forecast, columns, _ = _competition()
    real_milp = coordinated.milp
    results = []

    def stop_stage(objective, **kwargs):
        if len(results) == stage - 1:
            x = None
            if invalid:
                # Both alternatives are integer and fit capacities. At level two,
                # both detach (breaks F1); at three, flexible uses the lower-q path.
                x = np.zeros_like(objective)
                x[[4, 6] if stage == 2 else [1, 5]] = 1.0
                x[-1] = 0.0 if stage == 2 else 0.4
            return OptimizeResult(status=1, x=x)
        results.append(real_milp(objective, **kwargs))
        return results[-1]

    monkeypatch.setattr(coordinated, 'milp', stop_stage)
    plan = solve_columns(snapshot, forecast, cfg, columns)
    flat = [p for cols in columns.values() for p in cols]
    prior = [p for p, z in zip(flat, results[-1].x) if z > 0.5]
    assert all(chosen is previous for chosen, previous in zip(plan.chosen.values(), prior, strict=True))
    assert len(plan.diagnostics['stages']) == stage
    assert not plan.diagnostics['stages'][-1]['incumbent_verified']
    assert not plan.diagnostics['fallback_used']
    assert not plan.diagnostics['restricted_lexicographic_optimal']


def test_ordinary_delivery_still_improves_when_an_unreachable_user_pins_fairness():
    cfg, snapshot, forecast, a, _ = _fixture()
    reachable, unreachable = snapshot.terminals
    critical = _column(snapshot, reachable, a, airtime=0.3)
    full = _column(snapshot, reachable, a, airtime=0.7, normal=0.7, cost=1.0, full=True)
    columns = {reachable.id: [critical, full, _column(snapshot, reachable)],
               unreachable.id: [_column(snapshot, unreachable)]}
    plan = solve_columns(snapshot, forecast, cfg, columns)
    assert plan.diagnostics['stages'][1]['objective'] == 0.0
    assert plan.chosen[reachable.id] is full


@pytest.mark.parametrize('with_debt', [True, False])
def test_fallback_observes_debt_then_rotation_and_tries_hold_before_critical(monkeypatch, with_debt):
    cfg, snapshot, forecast, a, _ = _fixture()
    first, second = snapshot.terminals
    if with_debt:
        first = replace(first, delivered_critical_bits=0.0)
    snapshot = replace(snapshot, terminals=(second, first), decision_index=1)
    hold = _column(snapshot, first, a, action='hold', cost=0.95)
    new_first = _column(snapshot, first, a, cost=0.1)
    new_second = _column(snapshot, second, a, cost=0.1)
    first_detach, second_detach = (_column(snapshot, user) for user in (first, second))
    detach_then_recover = replace(new_first, proposal=first_detach.proposal, sequence=(None, a))
    columns = {first.id: [new_first, hold, first_detach, detach_then_recover],
               second.id: [new_second, second_detach]}
    monkeypatch.setattr(coordinated, 'milp', lambda *a, **kw: OptimizeResult(status=1, x=None))
    plan = solve_columns(snapshot, forecast, cfg, columns)
    assert plan.chosen[first.id] is (hold if with_debt else first_detach)
    assert plan.chosen[second.id] is (second_detach if with_debt else new_second)
    assert plan.diagnostics['fallback_used']
    assert not plan.diagnostics['restricted_lexicographic_optimal']


def test_joint_violation_counts_simultaneous_load_with_correlated_samples():
    cfg, snapshot, forecast, a, b = _fixture()
    other_outlet = Link(a.sat_id, b.gateway_id)
    rates = np.full((4, *forecast.rate_bps.shape), 256_000.0)
    sat = forecast.geometry.sat_index[a.sat_id]
    # A low rate for either user alone fits; only sample 0 has both low.
    rates[[0, 1], :, 0, sat] = 96_000.0
    rates[[0, 2], :, 1, sat] = 96_000.0
    forecast = replace(forecast, sample_load=np.zeros((4, *forecast.load.shape)), sample_rate_bps=rates)
    first, second = snapshot.terminals
    first_path = _column(snapshot, first, a, airtime=0.25, samples=4)
    second_path = _column(snapshot, second, other_outlet, airtime=0.25, samples=4)
    columns = {first.id: [first_path, _column(snapshot, first, samples=4)],
               second.id: [second_path, _column(snapshot, second, samples=4)]}
    overlapping = solve_columns(snapshot, forecast, cfg, columns)
    assert overlapping.diagnostics['predicted_joint_capacity_violation_rate'] == pytest.approx(0.25)

    split_at = snapshot.time_s + 0.3
    columns[first.id][0] = replace(first_path, segments=(replace(first_path.segments[0], end_s=split_at),))
    columns[second.id][0] = replace(second_path, segments=(replace(second_path.segments[0], start_s=split_at),))
    separate = solve_columns(snapshot, forecast, cfg, columns)
    assert separate.diagnostics['predicted_joint_capacity_violation_rate'] == 0.0


def test_interactive_tiers_share_one_deadline(monkeypatch):
    cfg, snapshot, forecast, columns, _ = _competition()
    cfg = cfg.model_copy(update={'planning': cfg.planning.model_copy(update={'budget_mode': 'interactive'})})
    ticks = iter((0.0, 0.1, 0.5, 0.6, 0.7, 1.2, 1.3))
    monkeypatch.setattr(coordinated, 'perf_counter', lambda: next(ticks))
    real_milp = coordinated.milp
    limits = []

    def bounded(objective, **kwargs):
        options = kwargs['options']
        assert 'node_limit' not in options
        limits.append(options['time_limit'])
        return real_milp(objective, **kwargs)

    monkeypatch.setattr(coordinated, 'milp', bounded)
    plan = solve_columns(snapshot, forecast, cfg, columns)
    assert limits == pytest.approx([0.9, 0.4])
    assert plan.diagnostics['interactive_time_limited']
    assert not plan.diagnostics['restricted_lexicographic_optimal']
    assert set(plan.timing_ms) == {'milp_critical_ms', 'milp_fairness_ms', 'solve_ms'}


def test_previous_tails_are_only_the_last_chosen_paths(monkeypatch):
    cfg, snapshot, forecast, columns, _ = _competition()
    passed = []

    def paths(snapshot, forecast, cfg, *, risk, previous):
        assert not risk
        passed.append(previous)
        if len(passed) == 2:
            return {ue: [paths[-1]] for ue, paths in columns.items()}
        return columns

    monkeypatch.setattr(coordinated, 'generate_paths', paths)
    planner = CoordinatedPlanner(cfg, risk=False)
    first = planner.solve(snapshot, forecast)
    second = planner.solve(snapshot, forecast)
    planner.solve(snapshot, forecast)
    assert passed[0] == {}
    assert all(passed[1][ue] is first.chosen[ue] for ue in columns)
    assert all(passed[2][ue] is second.chosen[ue] and second.chosen[ue].proposal.action == 'detach'
               for ue in columns)
