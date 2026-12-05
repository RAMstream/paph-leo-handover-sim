from dataclasses import dataclass, field
from math import ulp

import pytest

from paph.config import ExecutionConfig
from paph.environment.traffic import TrafficQueues
from paph.execution.admission import Admission, ResourceUsage
from paph.execution.handover import HandoverState, next_boundary
from paph.execution.monitor import ExecutionMonitor
from paph.execution.scheduler import schedule
from paph.simulation.types import Link, Proposal


@dataclass
class Frame:
    airtime: dict[str, float]
    gateways: dict[str, float]
    rates: dict[tuple[str, str], float] = field(default_factory=dict)
    unavailable: frozenset[tuple[str, Link]] = frozenset()

    def rate(self, site, link):
        return 0.0 if (site, link) in self.unavailable else self.rates.get((site, link.sat_id), 100.0)

    def sat_airtime_fraction(self, sat):
        return self.airtime[sat]

    def gateway_capacity(self, gw):
        return self.gateways[gw]


def admission(*states, mode="mbb"):
    cfg = ExecutionConfig(confirm_delay_s=0.3, mbb_hit_s=0.035, bbm_hit_s=0.7, dwell_s=10.0, mode=mode)
    return Admission({state.ue_id: state for state in states}, cfg)


def connect(state, link, tick=0, rate=100.0, alternatives=()):
    return Proposal(state.ue_id, "connect", link, rate, alternatives, tick)


def test_only_strictly_interior_clock_events_split_a_service_segment():
    now, end = 1.0, 1.5
    unit = ulp(now)
    # Confirmation at either edge (including rounding error) belongs to the
    # adjoining segment. An interior expiry must still interrupt service.
    edges = [None, now - 1, now, now + 4 * unit, end - 4 * unit, end, end + 1]
    assert next_boundary(now, end, edges) == end
    assert next_boundary(now, end, [*edges, end - 5 * unit]) == end - 5 * unit
    assert next_boundary(now, end, [*edges, end - 5 * unit, now + 5 * unit]) == now + 5 * unit


def test_repeated_proposal_keeps_exact_non_aligned_confirmation_and_interrupt_end():
    path = Link("a", "x")
    frame = Frame({"a": 1.0}, {"x": 100.0})
    state = HandoverState("1", "site")
    controller = admission(state)
    floors, debts = {"1": 40.0}, {"1": 0.0}
    controller.apply([connect(state, path)], frame, 0.0, 0, floors, debts, tick=0)
    for now, tick in ((0.0, 0), (0.2, 1)):
        assert controller.apply([connect(state, path, tick)], frame, now, tick, floors, debts, tick=tick) == []
    assert controller.settle(0.2, frame, floors, debts, 1) == []
    assert state.active is None
    when = next_boundary(0.2, 0.5, [state.confirm_at_s, state.interrupted_until_s])
    assert when == pytest.approx(0.3)
    events = controller.settle(when, frame, floors, debts, 1)
    assert [(e["type"], e["time_s"]) for e in events] == [("connected", when)]
    assert state.active == path
    assert state.dwell_until_s == pytest.approx(10.3)
    ready = next_boundary(when, 0.5, [state.confirm_at_s, state.interrupted_until_s])
    assert ready == pytest.approx(0.335)
    queues = {"1": TrafficQueues(200)}
    queues["1"].enqueue(0, 0.5, 40, 60)
    assert schedule(controller.states, frame, when, ready, queues, ResourceUsage()).usage.sat_airtime == {}
    allocation = schedule(controller.states, frame, ready, 0.5, queues, ResourceUsage())
    assert allocation.critical_bits["1"] > 0
    assert controller.settle(ready, frame, floors, debts, 1) == []


def test_same_satellite_gateway_switch_uses_only_one_airtime_floor():
    old, new = Link("a", "x"), Link("a", "y")
    state = HandoverState("1", "site", active=old, ever_connected=True)
    controller = admission(state)
    frame = Frame({"a": 1.0}, {"x": 100.0, "y": 100.0})
    floors, debts = {"1": 100.0}, {"1": 0.0}
    controller.apply([connect(state, new)], frame, 0.0, 0, floors, debts, tick=0)
    assert state.active == old and state.pending == new
    assert controller.active_floors(frame, floors) == ResourceUsage({"a": 1.0}, {"x": 100.0})
    assert controller.reservations(frame, floors) == ResourceUsage({}, {"y": 100.0})
    assert [e["type"] for e in controller.settle(0.3, frame, floors, debts, 0)] == ["gateway_switch"]
    assert state.active == new
    assert controller.reservations(frame, floors) == ResourceUsage()
    assert controller.active_floors(frame, floors) == ResourceUsage({"a": 1.0}, {"y": 100.0})


def test_failed_gateway_preparation_keeps_old_path_and_releases_other_pool():
    old, failed, alternate = Link("a", "x"), Link("b", "y"), Link("b", "z")
    incumbent = HandoverState("1", "site", active=old, ever_connected=True)
    other = HandoverState("2", "site")
    controller = admission(incumbent, other)
    frame = Frame({"a": 1.0, "b": 1.0}, {"x": 100.0, "y": 100.0, "z": 100.0})
    floors, debts = {"1": 100.0, "2": 100.0}, {"1": 0.0, "2": 0.0}
    controller.apply([connect(incumbent, failed)], frame, 0.0, 0, floors, debts, tick=0)
    assert controller.reservations(frame, floors).sat_airtime == {"b": 1.0}
    frame.unavailable = frozenset({("site", failed)})
    events = controller.settle(0.3, frame, floors, debts, 1)
    assert events == [{"type": "confirm_failed", "time_s": 0.3, "ue_id": "1", "target": failed,
                       "active": old, "reason": "physical"}]
    assert incumbent.active == old and incumbent.pending is None
    controller.apply([connect(other, failed, 1, alternatives=(alternate,))], frame, 0.3, 1, floors, debts, tick=1)
    assert other.pending == alternate
    assert controller.reservations(frame, floors) == ResourceUsage({"b": 1.0}, {"z": 100.0})


def test_busy_swap_rejected_but_batch_detach_releases_capacity_before_admission():
    a, b = Link("a", "x"), Link("b", "y")
    first = HandoverState("1", "site", active=a, ever_connected=True)
    second = HandoverState("2", "site", active=b, ever_connected=True)
    controller = admission(second, first)
    frame = Frame({"a": 1.0, "b": 1.0}, {"x": 100.0, "y": 100.0})
    floors, debts = {"1": 100.0, "2": 100.0}, {"1": 0.0, "2": 0.0}
    events = controller.apply([connect(first, b), connect(second, a)], frame, 0.0, 0, floors, debts, tick=0)
    assert [(e["type"], e["ue_id"]) for e in events] == [("capacity_rejected", "1"), ("capacity_rejected", "2")]
    assert (first.active, first.pending, second.active, second.pending) == (a, None, b, None)
    controller.apply([connect(first, b, 1), Proposal("2", "detach", None, 0.0, (), 1)],
                     frame, 0.5, 1, floors, debts, tick=1)
    assert (first.active, first.pending, second.active) == (a, b, None)
    assert controller.reservations(frame, floors) == ResourceUsage({"b": 1.0}, {"y": 100.0})


def test_bbm_interruption_outlasts_microstep_and_ends_without_another_confirmation():
    a, b = Link("a", "x"), Link("b", "y")
    state = HandoverState("1", "site", active=a, ever_connected=True)
    controller = admission(state, mode="bbm")
    frame = Frame({"a": 1.0, "b": 1.0}, {"x": 100.0, "y": 100.0})
    floors, debts = {"1": 100.0}, {"1": 0.0}
    controller.apply([connect(state, b)], frame, 0.0, 0, floors, debts, tick=0)
    assert state.active is None and state.pending == b
    when = next_boundary(0.0, 0.5, [state.confirm_at_s, state.interrupted_until_s])
    assert when == pytest.approx(0.3)
    assert [e["type"] for e in controller.settle(when, frame, floors, debts, 0)] == ["satellite_switch"]
    assert state.active == b and state.interrupted(0.5)
    end_hit = next_boundary(0.5, 1.0, [state.interrupted_until_s])
    assert end_hit == pytest.approx(0.7)
    queues = {"1": TrafficQueues(0)}
    queues["1"].enqueue(0.5, 0.5, 100, 0)
    assert not schedule(controller.states, frame, 0.5, end_hit, queues, ResourceUsage()).critical_bits
    assert schedule(controller.states, frame, end_hit, 1.0, queues, ResourceUsage()).critical_bits == pytest.approx({"1": 30})


def test_detaching_preparation_releases_both_reservations_before_new_request():
    link = Link("a", "x")
    previous = HandoverState("1", "site")
    incoming = HandoverState("2", "site")
    controller = admission(previous, incoming)
    frame = Frame({"a": 1.0}, {"x": 100.0})
    floors, debts = {"1": 100.0, "2": 100.0}, {"1": 0.0, "2": 0.8}
    controller.apply([connect(previous, link)], frame, 0.0, 0, floors, debts, tick=0)
    events = controller.apply([connect(incoming, link, 1), Proposal("1", "detach", None, 0.0, (), 1)],
                              frame, 0.1, 1, floors, debts, tick=1)
    assert [(e["type"], e["ue_id"]) for e in events] == [("cancel", "1"), ("prepare", "2")]
    assert controller.settle(0.3, frame, floors, debts, 1) == []
    assert [e["ue_id"] for e in controller.settle(0.4, frame, floors, debts, 1)] == ["2"]
    assert previous.active is None and incoming.active == link


def test_gateway_shrink_revokes_low_priority_preparation_and_preserves_active_floor():
    links = [Link(s, "x") for s in ("a", "b", "c")]
    kept = HandoverState("A", "site", active=links[0])
    low = HandoverState("B", "site")
    high = HandoverState("C", "site")
    controller = admission(high, low, kept)
    frame = Frame({link.sat_id: 1.0 for link in links}, {"x": 150.0})
    floors = {"A": 50.0, "B": 50.0, "C": 50.0}
    debts = {"A": 0.0, "B": 0.0, "C": 0.9}
    controller.apply([connect(low, links[1]), connect(high, links[2])], frame, 0.0, 0, floors, debts, tick=0)
    frame.gateways["x"] = 100.0
    events = controller.settle(0.1, frame, floors, debts, 0)
    assert [(e["type"], e["ue_id"]) for e in events] == [("cancel", "B")]
    assert kept.active == links[0] and high.pending == links[2] and low.pending is None
    assert controller.reservations(frame, floors).gateway_bits == {"x": 50.0}
    frame.gateways["x"] = 40.0
    assert controller.settle(0.3, frame, floors, debts, 0)[0]["type"] == "confirm_failed"
    assert kept.active == links[0] and not controller.reservations(frame, floors).gateway_bits
    assert controller.active_shortage(frame, floors)


def test_rotating_tie_break_is_independent_of_proposal_order():
    a, b = Link("a", "x"), Link("b", "x")
    frame = Frame({"a": 1.0, "b": 1.0}, {"x": 50.0})
    floors = {"1": 50.0, "2": 50.0}
    debts = {"1": 0.0, "2": 0.0}
    for index, expected in ((0, "1"), (1, "2"), (2, "1")):
        first, second = HandoverState("1", "site"), HandoverState("2", "site")
        controller = admission(second, first)
        controller.apply([connect(second, b), connect(first, a)], frame, 0.0, index, floors, debts, tick=0)
        assert [ue for ue, state in controller.states.items() if state.pending is not None] == [expected]


def test_progressive_filling_respects_both_pools_and_critical_tier():
    a, b, c = Link("a", "x"), Link("b", "x"), Link("a", "y")
    states = {ue: HandoverState(ue, site, active=link, requested_rate_bps=request)
              for ue, site, link, request in (("1", "p", a, 300), ("2", "q", b, 200), ("3", "r", c, 200))}
    frame = Frame({"a": 0.8, "b": 1.0}, {"x": 90.0, "y": 200.0},
                  {("p", "a"): 200, ("r", "a"): 200})
    traffic = {ue: TrafficQueues(200) for ue in states}
    for ue, critical_bps in (("1", 100), ("2", 50), ("3", 100)):
        traffic[ue].enqueue(0, 0.5, critical_bps, 100)
    allocation = schedule(states, frame, 0, 0.5, traffic, ResourceUsage())
    assert allocation.critical_bits == pytest.approx({"1": 30, "2": 15, "3": 50})
    assert sum(allocation.normal_bits.values()) == pytest.approx(0)
    assert allocation.shortage == {"1", "2"}
    assert allocation.usage.sat_airtime["a"] == pytest.approx(0.4)
    assert allocation.usage.gateway_bits["x"] == pytest.approx(45)
    traffic["3"].critical.serve(50, 0)
    assert schedule(states, frame, 0, 0.5, traffic, ResourceUsage()).normal_bits["3"] > 0
    states["3"].requested_rate_bps = 100
    assert schedule(states, frame, 0, 0.5, traffic, ResourceUsage()).normal_bits.get("3", 0.0) == 0


def test_zero_capacity_never_confirms_even_without_a_critical_floor():
    link = Link("a", "x")
    state = HandoverState("1", "site")
    controller = admission(state)
    frame = Frame({"a": 1.0}, {"x": 0.0})
    floors, debts = {"1": 0.0}, {"1": 0.0}
    events = controller.apply([connect(state, link)], frame, 0.0, 0, floors, debts, tick=0)
    assert [event["type"] for event in events] == ["capacity_rejected"]
    assert controller.settle(0.3, frame, floors, debts, 0) == []
    assert state.active is None and state.pending is None


def test_fifo_splitting_expiry_overflow_and_pending_conserve_bits():
    traffic = TrafficQueues(70)
    traffic.enqueue(0.0, 0.25, 40, 200)
    traffic.enqueue(0.25, 0.25, 40, 200)
    delivered = traffic.normal.serve(55, 0.25)
    assert [(b.arrived_s, b.bits) for b in delivered] == [(0.0, 50), (0.25, 5)]
    next_expiry = next_boundary(0.25, 0.75, [traffic.critical.next_expiry, traffic.normal.next_expiry])
    assert next_expiry == 0.5
    assert traffic.expire(next_expiry) == (10, 0)
    assert traffic.critical.bits == 10 and traffic.normal.bits == 15
    assert traffic.expire(2.25) == (10, 15)
    assert traffic.normal.dropped_bits == 45
    for queue in (traffic.critical, traffic.normal):
        assert queue.generated_bits == queue.delivered_bits + queue.dropped_bits + queue.bits


def test_hard_cooldown_is_per_fault_and_soft_trigger_is_persistent():
    monitor = ExecutionMonitor(0.5, 5.0)
    first = ("hard_fault", "1", Link("a", "x"))
    second = ("confirm_failed", "2", Link("b", "y"))
    assert monitor.evaluate(0) == "periodic"
    assert monitor.evaluate(1, [first]) == "hard_fault"
    assert monitor.evaluate(2, [first, second]) == "confirm_failed"
    assert monitor.evaluate(3, [first, second]) is None
    assert monitor.evaluate(4, [first, second]) is None
    assert monitor.evaluate(5, [first, second]) == "hard_fault"
    assert monitor.evaluate(6, [], {"1": 2.0}) is None
    assert monitor.evaluate(7, [], {"1": -2.0}) is None
    assert monitor.evaluate(8, [], {"1": 2.0}) is None
    assert monitor.evaluate(9, [], {"1": 2.0}) == "soft_deviation"
