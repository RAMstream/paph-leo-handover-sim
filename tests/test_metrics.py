import json

import numpy as np
import pytest

from paph.simulation.metrics import summarize
from paph.simulation.types import CAPACITY, PHYSICAL, SWITCH, Trace


def _trace(*, demand=True, delivered=False):
    one = np.array([[1.0]])
    association = np.full((1, 1), -1)
    generated = np.array([[[60.0, 0.0]]]) * demand
    served = generated * delivered
    return Trace(
        start_s=np.array([0.0]), end_s=np.array([1.0]), tick=np.array([0]),
        active_sat=association, active_gateway=association, pending_sat=association,
        pending_gateway=association, confirm_at_s=association, queue_bits=np.zeros((1, 1, 2)),
        delivered_bits=served, critical_demand=np.array([[demand]]), shortage=np.array([[False]]),
        outage_causes=np.array([[0 if delivered else CAPACITY | PHYSICAL | SWITCH]]),
        sat_budget_s=one, sat_used_s=np.zeros_like(one), sat_reserved_s=np.zeros_like(one),
        gateway_budget_bits=one * 60.0, gateway_used_bits=served[:, :, 0], gateway_reserved_bits=np.zeros_like(one),
        generated_bits=generated, dropped_bits=generated - served, pending_bits=np.zeros((1, 2)),
        latency_samples=(np.array([[0.0, 10.0, 30.0], [20.0, 30.0, 30.0]])
                         if delivered else np.empty((0, 3))),
    )


@pytest.mark.parametrize("demand", [False, True])
def test_empty_service_metrics_are_json_null_and_overlap_is_not_summed(demand):
    s = summarize(_trace(demand=demand), [], ["ue"], ["sat"], ["gw"])
    assert s["jain"] is s["p95_one_way_delay_ms"] is None
    assert s["no_service"] is True
    assert s["critical_unserved_ue_s"] == float(demand)
    assert s["critical_unserved_ue_time_ratio"] == (1.0 if demand else None)
    assert s["critical_loss"] == (1.0 if demand else None)
    assert set(s["critical_outage_by_cause_ue_s"].values()) == {float(demand)}
    json.dumps(s, allow_nan=False)


def test_p95_uses_delivered_bits_and_within_segment_timing():
    s = summarize(_trace(delivered=True), [], ["ue"], ["sat"], ["gw"])
    assert s["p95_one_way_delay_ms"] == pytest.approx(29.0)
    assert s["goodput_bps"] == 60.0
    assert s["gateway_utilization"] == {"gw": 1.0}
    assert s["no_service"] is False
    assert s["jain"] == 1.0
