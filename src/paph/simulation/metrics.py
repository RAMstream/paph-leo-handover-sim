"""Service metrics used both after execution and when verifying a saved run."""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

import numpy as np

from paph.simulation.types import CAPACITY, PHYSICAL, SWITCH, Trace


def _ratio(n: float, d: float) -> float | None:
    return float(n / d) if d > 0 else None


def _latency_quantile(samples: np.ndarray, quantile: float) -> float | None:
    """Within each FIFO slice, delivery is uniform in time and weighted by bits."""
    if samples.size == 0:
        return None
    left, right, bits = samples.T
    values, inverse = np.unique(np.r_[left, right], return_inverse=True)
    li, ri = np.split(inverse, 2)
    point = li == ri
    atom = np.bincount(li[point], weights=bits[point], minlength=len(values))
    slope = bits[~point] / (right[~point] - left[~point])
    slope_change = (np.bincount(li[~point], weights=slope, minlength=len(values)) -
                    np.bincount(ri[~point], weights=slope, minlength=len(values)))
    density = np.maximum(np.cumsum(slope_change), 0.0)
    mass = density[:-1] * np.diff(values)
    through = np.cumsum(atom + np.r_[0.0, mass])
    target = quantile * float(bits.sum())
    index = min(int(np.searchsorted(through, target)), len(values) - 1)
    if index == 0 or through[index] - atom[index] < target or density[index - 1] <= 0:
        return float(values[index])
    return min(float(values[index]), float(values[index - 1] + (target - through[index - 1]) / density[index - 1]))


def _utilization(used: np.ndarray, budget: np.ndarray) -> list[float | None]:
    return [_ratio(actual, limit) for actual, limit in zip(used.sum(axis=0), budget.sum(axis=0))]


def summarize(trace: Trace, events: Sequence[dict[str, object]], terminal_ids: Sequence[str],
              sat_ids: Sequence[str], gateway_ids: Sequence[str]) -> dict[str, object]:
    generated = trace.generated_bits.sum(axis=0)
    delivered = trace.delivered_bits.sum(axis=0)
    dropped = trace.dropped_bits.sum(axis=0)
    pending = trace.pending_bits
    np.testing.assert_allclose(generated, delivered + dropped + pending, rtol=2e-12, atol=1e-8,
                               err_msg="Generated bits do not balance delivered, expired and pending bits")
    lengths = trace.end_s - trace.start_s
    duration = float(lengths.sum())
    elapsed = lengths[:, None]
    total_generated = generated.sum(axis=1)
    total_delivered = delivered.sum(axis=1)
    scored = total_generated > 0
    rates = total_delivered[scored] / total_generated[scored]
    debt_bits = np.maximum(0.95 * total_generated - total_delivered, 0.0)
    sat_occupancy = trace.sat_used_s + trace.sat_reserved_s
    gw_occupancy = trace.gateway_used_bits + trace.gateway_reserved_bits
    sat_violations = np.count_nonzero(sat_occupancy > trace.sat_budget_s + 1e-9)
    gw_violations = np.count_nonzero(gw_occupancy > trace.gateway_budget_bits + 1e-6)
    demanded = trace.critical_demand
    interrupted = demanded & (trace.delivered_bits[:, :, 0] <= 0)
    units = Counter(event["type"] for event in events)
    denomin = float(np.sum(demanded * elapsed))
    not_served = float(np.sum(interrupted * elapsed))
    causes = trace.outage_causes
    verified = [event for event in events if event["type"] == "forecast_verification"]
    violation_rates = [rate for event in events if event["type"] == "decision"
                       if (rate := event.get("diagnostics", {}).get("predicted_joint_capacity_violation_rate")) is not None]
    return {
        "duration_s": duration,
        "generated_bits": float(generated.sum()),
        "delivered_bits": float(delivered.sum()),
        "dropped_bits": float(dropped.sum()),
        "pending_bits": float(pending.sum()),
        "critical_loss": _ratio(dropped[:, 0].sum(), generated[:, 0].sum()),
        "critical_pending_ratio": _ratio(pending[:, 0].sum(), generated[:, 0].sum()),
        "critical_unserved_ue_time_ratio": _ratio(not_served, denomin),
        "critical_unserved_ue_s": not_served,
        "critical_demand_ue_s": denomin,
        "critical_shortage_ue_s": float(np.sum(trace.shortage * elapsed)),
        "critical_outage_by_cause_ue_s": {
            name: float(np.sum(interrupted * ((causes & flag) != 0) * elapsed))
            for name, flag in (("physical", PHYSICAL), ("capacity", CAPACITY), ("switch", SWITCH))
        },
        "goodput_bps": _ratio(delivered.sum(), duration),
        "p10_satisfaction": float(np.quantile(rates, 0.1, method="linear")) if rates.size else None,
        "worst_satisfaction": float(rates.min()) if rates.size else None,
        "jain": _ratio(rates.sum() ** 2, len(rates) * (rates @ rates)),
        "no_service": not np.any(total_delivered > 0).item(),
        "service_debt_bits": float(debt_bits.sum()),
        "p95_one_way_delay_ms": _latency_quantile(trace.latency_samples, 0.95),
        "satellite_switch_count": units["satellite_switch"],
        "gateway_switch_count": units["gateway_switch"],
        "reconnection_count": units["reconnected"],
        "confirmation_failure_count": units["confirm_failed"],
        "physical_path_loss_count": units["active_lost"],
        "predicted_joint_capacity_violation_rate": _ratio(sum(violation_rates), len(violation_rates)),
        "observed_load_upper_coverage": _ratio(sum(e["load_hits"] for e in verified), sum(e["load_count"] for e in verified)),
        "observed_rate_lower_coverage": _ratio(sum(e["rate_hits"] for e in verified), sum(e["rate_count"] for e in verified)),
        "capacity_rejection_count": units["capacity_rejected"],
        "constraint_violation_count": int(sat_violations + gw_violations),
        "satellite_utilization": dict(zip(sat_ids, _utilization(sat_occupancy, trace.sat_budget_s))),
        "gateway_utilization": dict(zip(gateway_ids, _utilization(gw_occupancy, trace.gateway_budget_bits))),
        "terminals": [{
            "id": uid,
            "generated_bits": gen.tolist(), "delivered_bits": got.tolist(),
            "dropped_bits": loss.tolist(), "pending_bits": queued.tolist(),
            "satisfaction": _ratio(got.sum(), gen.sum()), "service_debt_bits": float(debt),
        } for uid, gen, got, loss, queued, debt in zip(terminal_ids, generated, delivered, dropped, pending, debt_bits)],
    }
