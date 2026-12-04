from dataclasses import replace

import numpy as np
import pytest

from paph.config import scenario_config
from paph.environment.scenario import build_world
from paph.planning.calibration import (
    ARPrior,
    CalibrationKey,
    CalibrationPriors,
    CalibrationTrace,
    fit_calibration,
    fit_priors,
    load_calibration,
    save_calibration,
)
from paph.planning.predictor import RollingPredictor
from paph.simulation.types import DecisionSnapshot, Link, TerminalView


@pytest.fixture
def world_config():
    cfg = scenario_config('tiny', overrides={'duration_s': 16.0, 'dt_plan': 1.0, 'horizon_steps': 3})
    world = build_world(cfg)
    return replace(world, background_load=np.full_like(world.background_load, 0.5),
                   site_attenuation_db=np.zeros_like(world.site_attenuation_db),
                   satellite_fault=np.zeros_like(world.satellite_fault),
                   gateway_fault=np.zeros_like(world.gateway_fault)), cfg


def _snapshot(world, tick, *, terminals=(), decision_index=3):
    frame = world.frame(tick)
    return DecisionSnapshot(tick=tick, time_s=frame.time_s, decision_index=decision_index,
                            terminals=terminals, frame=frame, active_airtime={}, pending_airtime={},
                            active_gateway_bps={}, pending_gateway_bps={})


def _active_terminal(world):
    geo = world.geometry
    return TerminalView(id='ue', site_id=geo.site_ids[0], active=Link(geo.sat_ids[0], geo.gateway_ids[0]),
                        pending=None, confirm_at_s=None, dwell_until_s=0.0, interrupted_until_s=0.0,
                        pending_origin=None, requested_rate_bps=0.0, critical_bps=0.0, normal_bps=0.0,
                        critical_queue=(), normal_queue=(), generated_critical_bits=0.0,
                        generated_normal_bits=0.0, delivered_critical_bits=0.0, delivered_normal_bits=0.0)


def _prior(geo, cfg, *, phi=0.5):
    key = CalibrationKey.from_geometry(geo, cfg)
    n, m = len(key.sat_ids), len(key.sites)
    return CalibrationPriors(key, ARPrior(np.full(n, 0.5), np.full(n, phi), np.full(n, 0.1)),
                             ARPrior(np.zeros(m), np.full(m, phi), np.ones(m)))


def _trace(geo, priors, *, load_after=0.5, attenuation_after=0.0):
    shape = priors.key.block_ticks + 1
    load = np.empty((shape, len(geo.full_sat_ids)))
    attenuation = np.empty((shape, len(geo.site_ids)))
    load[0] = 0.5
    attenuation[0] = 0.0
    load[1:] = load_after
    attenuation[1:] = attenuation_after
    return CalibrationTrace(geo.full_sat_ids, geo.site_ids, load, attenuation)


def _calibration(world, cfg):
    priors = _prior(world.geometry, cfg)
    return fit_calibration(world.geometry, cfg, [_trace(world.geometry, priors)], priors=priors)


def test_future_truth_cannot_change_point_or_risk_forecast(world_config):
    world, cfg = world_config
    calibration = _calibration(world, cfg)
    modified = {}
    for name, value in (('background_load', 0.99), ('site_attenuation_db', 70), ('satellite_fault', True),
                        ('gateway_fault', True), ('gateway_capacity_bps', 0), ('arrival_rates_bps', 12)):
        changed = getattr(world, name).copy()
        changed[2:] = value
        modified[name] = changed
    forecasts = []
    for candidate in (world, replace(world, **modified)):
        predictor = RollingPredictor(candidate.geometry, calibration, cfg.selector_config())
        predictor.observe(_snapshot(candidate, 0))
        predictor.observe(_snapshot(candidate, 1))
        forecasts.append(predictor.forecast(1, 3, sample=True))
    for field in ('load', 'rate_bps', 'feeder_up', 'gateway_bps', 'sample_load', 'sample_rate_bps',
                  'budget_load', 'budget_rate_bps'):
        np.testing.assert_array_equal(getattr(forecasts[0], field), getattr(forecasts[1], field))


def test_current_row_and_subplanning_geometry_are_used_at_absolute_ticks(world_config):
    world, cfg = world_config
    predictor = RollingPredictor(world.geometry, _calibration(world, cfg), cfg.selector_config())
    snapshot = _snapshot(world, 23)  # fixture is invisible at ticks [24, 28)
    predictor.observe(snapshot)
    nominal = predictor.forecast(23, 3)
    sampled = predictor.forecast(23, 3, sample=True)
    for view in (nominal, sampled):
        assert (view.start_tick, view.horizon_steps, view.step_ticks) == (23, 3, 2)
        np.testing.assert_array_equal(view.load[0], snapshot.frame.background_load[world.geometry.sat_gather])
        np.testing.assert_array_equal(view.rate_bps[0], snapshot.frame.rate_bps)
        assert view.rate_bps[0].max() > 0 and view.rate_bps[5].max() > 0
        assert not view.rate_bps[1:5].any()  # includes the second microstep of the first planning layer
    assert nominal.sample_load is nominal.sample_rate_bps is nominal.budget_load is nominal.budget_rate_bps is None
    np.testing.assert_array_equal(nominal.rate_bps, sampled.rate_bps)
    np.testing.assert_array_equal(nominal.load, sampled.load)
    np.testing.assert_array_equal(sampled.budget_rate_bps[0], snapshot.frame.rate_bps)
    np.testing.assert_array_equal(sampled.budget_load[0], nominal.load[0])
    assert np.all(sampled.sample_rate_bps[:, 0] == snapshot.frame.rate_bps)
    assert np.all(sampled.sample_load[:, 0] == nominal.load[0])


def test_observed_hard_faults_persist_in_forecast_until_reobserved(world_config):
    world, cfg = world_config
    sat_fault, gateway_fault = world.satellite_fault.copy(), world.gateway_fault.copy()
    sat_fault[0, 0], gateway_fault[0, 0] = True, True
    world = replace(world, satellite_fault=sat_fault, gateway_fault=gateway_fault)
    predictor = RollingPredictor(world.geometry, _calibration(world, cfg), cfg.selector_config())
    predictor.observe(_snapshot(world, 0))
    failed = predictor.forecast(0, 3, sample=True)
    assert not failed.feeder_up[:, 0, :].any()  # known satellite failure, every outlet
    assert not failed.feeder_up[:, :, 0].any()  # known gateway failure, every satellite
    assert failed.gateway_bps[0] == 0.0
    assert not failed.rate_bps[..., 0].any()
    assert not failed.sample_rate_bps[..., 0].any()
    predictor.observe(_snapshot(world, 1))
    recovered = predictor.forecast(1, 3, sample=True)
    assert recovered.feeder_up[:, 0, 0].all()
    assert recovered.rate_bps[:, 0, 0].min() > 0
    assert recovered.gateway_bps[0] > 0.0


def test_soft_deviation_scores_the_previously_issued_microstep_before_update(world_config):
    world, cfg = world_config
    load = world.background_load.copy()
    load[1:3, 0] = 0.7
    world = replace(world, background_load=load)
    terminal = _active_terminal(world)
    predictor = RollingPredictor(world.geometry, _calibration(world, cfg), cfg.selector_config())
    assert predictor.observe(_snapshot(world, 0, terminals=(terminal,))).standardized_deviations == {}
    # No decision forecast between observations: the monitor's forecast is still issued each tick.
    one = predictor.observe(_snapshot(world, 1, terminals=(terminal,)))
    assert one.standardized_deviations[terminal.id] == pytest.approx(2.0)
    two = predictor.observe(_snapshot(world, 2, terminals=(terminal,)))
    assert two.standardized_deviations[terminal.id] == pytest.approx((0.7 - 0.625) / np.sqrt(0.0175))
    assert predictor.observe(_snapshot(world, 4, terminals=(terminal,))).standardized_deviations == {}


def test_only_complete_contiguous_online_blocks_enter_the_sample_pool(world_config):
    world, cfg = world_config
    calibration = _calibration(world, cfg)
    load = world.background_load.copy()
    load[1:] = 0.75
    world = replace(world, background_load=load)
    predictor = RollingPredictor(world.geometry, calibration, cfg.selector_config())
    ticks = calibration.key.block_ticks
    for tick in range(ticks):
        predictor.observe(_snapshot(world, tick))
    before = predictor.forecast(ticks - 1, 3, sample=True)
    assert predictor.mature_block_count == 0
    np.testing.assert_allclose(before.sample_load, np.broadcast_to(before.load, before.sample_load.shape))
    predictor.observe(_snapshot(world, ticks))
    after = predictor.forecast(ticks, 3, sample=True)
    assert predictor.mature_block_count == 1
    assert np.any(np.abs(after.sample_load - after.load) > 0.01)

    gapped = RollingPredictor(world.geometry, calibration, cfg.selector_config())
    for tick in (*range(ticks), ticks + 1):
        gapped.observe(_snapshot(world, tick))
    assert gapped.mature_block_count == 0


def test_joint_samples_preserve_shared_draws_after_compaction_and_ar_recursion(world_config):
    world, cfg = world_config
    original = world.geometry
    # Keep only sat B geometrically, but keep telemetry for both A and B.
    geo = replace(original, sat_ids=(original.sat_ids[1],), sat_gather=np.array([1]),
                  elevation_deg=original.elevation_deg[..., 1:], rem_vis_s=original.rem_vis_s[..., 1:],
                  clear_snr_db=original.clear_snr_db[..., 1:], range_km=original.range_km[..., 1:],
                  user_delay_ms=original.user_delay_ms[..., 1:], feeder_delay_ms=original.feeder_delay_ms[:, 1:])
    world = replace(world, geometry=geo)
    priors = _prior(geo, cfg)
    traces = [_trace(geo, priors, load_after=[0.5, 0.75], attenuation_after=64.0),
              _trace(geo, priors, load_after=[0.5, 0.25], attenuation_after=0.0)]
    calibration = fit_calibration(geo, cfg, traces, priors=priors)
    predictor = RollingPredictor(geo, calibration, cfg.selector_config())
    predictor.observe(_snapshot(world, 0))
    view = predictor.forecast(0, 3, sample=True)
    assert np.all(view.load == 0.5)
    storm = view.sample_load[:, 1, 0] > 0.5
    assert storm.any() and (~storm).any()
    assert np.all(view.sample_load[storm, 1:, 0] == 0.75)
    assert np.all(view.sample_load[~storm, 1:, 0] == 0.25)
    assert not view.sample_rate_bps[storm, 1:, 0, 0].any()
    assert np.all(view.sample_rate_bps[~storm, 1:, 0, 0] > 0)
    assert np.all(view.budget_load[1:] == 0.75)
    assert not view.budget_rate_bps[1:, 0, 0].any()
    # The window length must not alter the RNG prefix, including after a block boundary.
    extended = predictor.forecast(0, 6, sample=True)
    other = predictor.forecast(0, 7, sample=True)
    np.testing.assert_array_equal(extended.sample_load, other.sample_load[:, :12])
    np.testing.assert_array_equal(extended.sample_rate_bps, other.sample_rate_bps[:, :12])


def test_missing_observation_calibration_or_geometry_tail_fails_explicitly(world_config):
    world, cfg = world_config
    predictor = RollingPredictor(world.geometry, None, cfg.selector_config())
    with pytest.raises(ValueError, match='current observation'):
        predictor.forecast(0, 1)
    predictor.observe(_snapshot(world, 1))
    with pytest.raises(ValueError, match='current observation'):
        predictor.forecast(0, 1)
    with pytest.raises(ValueError, match='frozen calibration'):
        predictor.forecast(1, 1, sample=True)
    with pytest.raises(ValueError, match='geometry grid'):
        predictor.forecast(1, 100)


def test_prior_fit_uses_observed_identity_series_without_bridging_traces(world_config):
    world, cfg = world_config
    geo = world.geometry
    n = CalibrationKey.from_geometry(geo, cfg).block_ticks + 1
    time = np.arange(n)[:, None]
    load = 0.25 * np.array([0.5, 0.75])**time
    attenuation = 2 * np.array([0.25, 0.75])**time
    traces = [CalibrationTrace(geo.full_sat_ids, geo.site_ids, 0.5 + sign * load, 8.0 + sign * attenuation)
              for sign in (1, -1)]
    priors = fit_priors(geo, cfg, traces)
    np.testing.assert_allclose(priors.load.mean, [0.5, 0.5])
    np.testing.assert_allclose(priors.load.phi, [0.5, 0.75])
    np.testing.assert_allclose(priors.attenuation.phi_at(2 * geo.dt_sim, geo.dt_sim), [0.25**2, 0.75**2])
    np.testing.assert_allclose(priors.load.innovation_scale, 0, atol=1e-8)
    formal = fit_calibration(geo, cfg, [_trace(geo, priors, load_after=0.75)], priors=priors)
    assert formal.priors is priors
    np.testing.assert_allclose(formal.load_innovations[0, :2], [[0.25, 0.25], [0.125, 0.0625]])
    # Individual fragments shorter than four planning steps cannot complete each other.
    fragments = [replace(trace, load=trace.load[:n-1], attenuation_db=trace.attenuation_db[:n-1])
                 for trace in traces]
    with pytest.raises(ValueError, match='complete four-planning-step'):
        fit_calibration(geo, cfg, fragments, priors=priors)


def test_calibration_round_trip_reuses_identity_across_phase_and_duration(tmp_path, world_config):
    world, cfg = world_config
    original = _calibration(world, cfg)
    hashes = save_calibration(original, tmp_path)
    other_cfg = scenario_config('tiny', overrides={'duration_s': 5.0, 'dt_plan': 1.0, 'phase_s': 123.0})
    geo = build_world(other_cfg).geometry
    loaded = load_calibration(tmp_path, geo, other_cfg, expected_hash=hashes['predictor.json'])
    assert loaded.key.fingerprint == original.key.fingerprint
    np.testing.assert_array_equal(loaded.load_innovations, original.load_innovations)
    np.testing.assert_array_equal(loaded.attenuation_innovations, original.attenuation_innovations)
    np.testing.assert_array_equal(loaded.priors.load.phi, original.priors.load.phi)
    with pytest.raises(ValueError, match='manifest SHA-256'):
        load_calibration(tmp_path, geo, other_cfg, expected_hash='wrong')


@pytest.mark.parametrize('filename', ['predictor.json', 'blocks.npz'])
def test_calibration_rejects_missing_or_tampered_payload(tmp_path, world_config, filename):
    world, cfg = world_config
    path = tmp_path / filename
    save_calibration(_calibration(world, cfg), tmp_path)
    original = path.read_bytes()
    if filename == 'predictor.json':
        path.write_bytes(original.replace(b'"version":1', b'"version":2'))
    else:
        path.write_bytes(original + b'extra')
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        load_calibration(tmp_path, world.geometry, cfg)
    path.unlink()
    with pytest.raises(ValueError, match=filename):
        load_calibration(tmp_path, world.geometry, cfg)


def test_calibration_rejects_mismatched_axes_or_identity(tmp_path, world_config):
    world, cfg = world_config
    geo = world.geometry
    priors = _prior(geo, cfg)
    trace = _trace(geo, priors)
    for field, match in (('sat_ids', 'satellite ID'), ('site_ids', 'site ID')):
        swapped = replace(trace, **{field: tuple(reversed(getattr(trace, field)))})
        with pytest.raises(ValueError, match=match):
            fit_priors(geo, cfg, [swapped])
    save_calibration(_calibration(world, cfg), tmp_path)
    with pytest.raises(ValueError, match='satellite ID axis'):
        load_calibration(tmp_path, replace(geo, full_sat_ids=geo.full_sat_ids[::-1]), cfg)
    with pytest.raises(ValueError, match='orbit or time-grid fingerprint'):
        load_calibration(tmp_path, replace(geo, orbit_fingerprint='different-orbit'), cfg)
    with pytest.raises(ValueError, match='orbit or time-grid fingerprint'):
        load_calibration(tmp_path, geo, cfg.model_copy(update={'dt_plan': 2.0}))
    with pytest.raises(ValueError, match='site ID or coordinates'):
        other_site = cfg.sites[0].model_copy(update={'lat_deg': cfg.sites[0].lat_deg + 0.1})
        load_calibration(tmp_path, geo, cfg.model_copy(update={'sites': (other_site, *cfg.sites[1:])}))
