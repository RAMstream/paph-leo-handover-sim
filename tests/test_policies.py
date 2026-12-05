from dataclasses import replace

import numpy as np
import pytest

from paph.config import scenario_config
from paph.environment.scenario import build_world
from paph.planning.calibration import CalibrationTrace, fit_calibration
from paph.policies.base import POLICY_IDS, build_selector
from paph.simulation.engine import run_simulation


@pytest.fixture(scope="module")
def inputs():
    cfg = scenario_config("tiny", overrides={"duration_s": 2.0, "dt_plan": 1.0, "horizon_steps": 2})
    world = build_world(cfg)
    training = build_world(scenario_config("tiny", overrides={"duration_s": 8.0, "dt_plan": 1.0, "seed": 11}))
    geometry = training.geometry
    n = 16
    trace = CalibrationTrace(geometry.full_sat_ids, geometry.site_ids, training.background_load[:n],
                             training.site_attenuation_db[:n])
    calibration = fit_calibration(geometry, cfg, [trace])
    return cfg, replace(world, calibration=calibration)


@pytest.mark.parametrize("policy", POLICY_IDS)
def test_future_exogenous_failure_does_not_change_first_proposal(inputs, policy):
    cfg, world = inputs
    faults = world.satellite_fault.copy()
    faults[1:] = True
    load = world.background_load.copy()
    load[1:] = 1.0
    changed = replace(world, satellite_fault=faults, background_load=load)
    proposals = []
    for scenario in (world, changed):
        result = run_simulation(build_selector(policy, cfg.selector_config()), scenario, cfg)
        first = [event for event in result.events if event['type'] == 'proposal' and event['time_s'] == 0.0]
        assert {e['ue_id'] for e in first} == set(world.terminal_ids)
        assert result.summary['constraint_violation_count'] == 0
        proposals.append(first)
    assert proposals[0] == proposals[1]


def test_risk_requires_matching_calibration(inputs):
    cfg, world = inputs
    with pytest.raises(ValueError, match='(?i)calibration'):
        run_simulation(build_selector('risk_aware_mpc', cfg.selector_config()), replace(world, calibration=None), cfg)


def test_smoke_has_a_replayable_confirmation_failure_and_recovery():
    cfg = scenario_config('tiny')
    result = run_simulation(build_selector('strongest_signal', cfg.selector_config()), build_world(cfg), cfg)
    failures = [e for e in result.events if e['type'] == 'confirm_failed']
    assert failures and all(e['time_s'] == 0.5 for e in failures)
    assert all(e['target']['gateway_id'] == 'GW-North' for e in failures)
    later = [e for e in result.events if e['type'] == 'connected' and e['time_s'] > 0.5]
    assert later and result.summary['goodput_bps'] > 0
