from dataclasses import replace
import math

import numpy as np
import pytest

from paph.config import scenario_config
from paph.environment.channel import compute_rate_bps
from paph.environment.scenario import build_world
from paph.simulation.types import Link


SAT_A = 'LEO-P00-S00'
SAT_B = 'LEO-P00-S01'


def test_fixture_retains_alternate_feeders_and_has_a_timed_common_outage():
    world = build_world(scenario_config('tiny', overrides={'duration_s': 30.0}))
    frame = world.frame(0)
    north_a, east_a, east_b = Link(SAT_A, 'GW-North'), Link(SAT_A, 'GW-East'), Link(SAT_B, 'GW-East')
    assert frame.ordered_links('site-01') == (north_a, east_a, east_b)
    assert frame.ordered_links('site-02') == (north_a, east_a)
    assert frame.rate('site-01', north_a) == frame.rate('site-01', east_a) > 0.0
    assert frame.rate('site-01', Link(SAT_B, 'GW-North')) == 0.0
    assert frame.delay_ms('site-01', north_a) == pytest.approx(8.0 + (650.0 + 640.0) / 299.792458)
    assert world.frame(23).ordered_links('site-01')
    assert world.frame(24).ordered_links('site-01') == ()
    assert world.frame(27).ordered_links('site-02') == ()
    assert world.frame(28).ordered_links('site-02')
    assert world.frame(60).ordered_links('site-01')
    assert world.geometry.rem_vis_s[23, 0, 0] == 0.5


def test_faults_remove_physical_paths_without_conflating_rate_and_capacity():
    world = build_world(scenario_config('tiny'))
    gateway_fault = world.gateway_fault.copy()
    satellite_fault = world.satellite_fault.copy()
    capacity = world.gateway_capacity_bps.copy()
    gateway_fault[0, world.geometry.gateway_index['GW-North']] = True
    satellite_fault[0, world.geometry.full_sat_index[SAT_B]] = True
    capacity[0, world.geometry.gateway_index['GW-East']] = 0
    frame = replace(world, satellite_fault=satellite_fault, gateway_fault=gateway_fault, gateway_capacity_bps=capacity).frame(0)
    east_a = Link(SAT_A, 'GW-East')
    north_a = Link(SAT_A, 'GW-North')
    assert frame.ordered_links('site-01') == (east_a,)
    assert frame.rate('site-01', east_a) > 0.0
    assert frame.rate('site-01', north_a) == 0.0
    assert math.isinf(frame.delay_ms('site-01', north_a))
    assert frame.gateway_capacity('GW-East') == 0.0
    assert frame.gateway_capacity('GW-North') == 0.0
    assert frame.sat_airtime_fraction(SAT_B) == 0.0
    assert frame.sat_airtime_fraction(SAT_A) == 1.0 - frame.background_load[0]


def test_walker_geometry_crops_to_the_union_across_sites_not_the_telemetry_axis():
    cfg = scenario_config('tiny', overrides={
        'orbit_dataset_id': 'synthetic',
        'constellation': {'sats_per_plane': 4, 'inclination_deg': 0.0},
        'sites': [
            {'id': 'site-01', 'lat_deg': 0.0, 'lon_deg': 0.0},
            {'id': 'site-02', 'lat_deg': 0.0, 'lon_deg': 180.0},
        ],
        'gateways': [{'id': 'prime', 'lat_deg': 0.0, 'lon_deg': 0.0,
                      'capacity_bps': 1000000.0, 'base_terrestrial_ms': 8.0}],
        'scenario': {'gateway_id': 'prime'},
        'execution': {'confirm_delay_s': 0.3},
    })
    world = build_world(cfg)
    geometry = world.geometry
    assert geometry.sat_ids == (SAT_A, 'LEO-P00-S02')
    assert tuple(geometry.sat_gather) == (0, 2)
    assert len(world.frame(0).background_load) == len(geometry.full_sat_ids) == 4
    assert geometry.elevation_deg[0, 0, 0] == pytest.approx(90.0)
    assert geometry.elevation_deg[0, 1, 1] == pytest.approx(90.0)
    assert geometry.range_km[0, 0, 0] == pytest.approx(cfg.constellation.altitude_km)
    assert geometry.feeder_delay_ms[0, 0, 0] == pytest.approx(8.0 + 550.0 / 299.792458)
    assert math.isinf(geometry.feeder_delay_ms[0, 1, 0])
    assert world.frame(0).ordered_links('site-01') == (Link(SAT_A, 'prime'),)
    assert world.frame(0).ordered_links('site-02') == ()
    assert geometry.times_s[-1] == 30.5
    with pytest.raises(IndexError):
        world.frame(-1)
    with pytest.raises(IndexError):
        world.frame(len(geometry.times_s))


def test_random_prefixes_survive_a_wider_world_and_longer_forecast():
    overrides = {'orbit_dataset_id': 'synthetic', 'duration_s': 20.0, 'seed': 87,
                 'constellation': {'num_planes': 2, 'sats_per_plane': 2}}
    cfg = scenario_config('tiny', terminal_count=2, overrides=overrides)
    short = build_world(cfg)
    long = build_world(scenario_config('tiny', terminal_count=3, overrides={
        **overrides, 'horizon_steps': 5, 'constellation': {'num_planes': 3, 'sats_per_plane': 2},
        'sites': [{'id': 'site-00', 'lat_deg': 0.0, 'lon_deg': 0.0}, *(s.model_dump() for s in cfg.sites)],
        'gateways': [{'id': 'GW-A', 'lat_deg': 0.0, 'lon_deg': 0.0,
                      'capacity_bps': 1500000.0, 'base_terrestrial_ms': 10.0},
                     *(g.model_dump() for g in cfg.gateways)],
    }))
    prefix = slice(len(short.geometry.times_s))
    for name in ('background_load', 'satellite_fault'):
        indices = [long.geometry.full_sat_index[sat] for sat in short.geometry.full_sat_ids]
        np.testing.assert_array_equal(getattr(short, name), getattr(long, name)[prefix, indices])
    sites = [long.geometry.site_index[site] for site in short.geometry.site_ids]
    gateways = [long.geometry.gateway_index[gateway] for gateway in short.geometry.gateway_ids]
    np.testing.assert_array_equal(short.site_attenuation_db, long.site_attenuation_db[prefix, sites])
    np.testing.assert_array_equal(short.gateway_fault, long.gateway_fault[prefix, gateways])
    np.testing.assert_array_equal(short.gateway_capacity_bps, long.gateway_capacity_bps[prefix, gateways])
    np.testing.assert_array_equal(short.arrival_rates_bps, long.arrival_rates_bps[prefix, :2])
    assert np.any(short.satellite_fault)
    assert np.any(short.site_attenuation_db)
    assert np.any(short.gateway_fault)


def test_current_frame_exposes_no_future_stochastic_backing_storage():
    world = build_world(scenario_config('tiny'))
    frame_before = world.frame(0)
    changes = {}
    for name in ('background_load', 'site_attenuation_db', 'satellite_fault', 'gateway_fault', 'gateway_capacity_bps'):
        current = getattr(frame_before, name)
        backing = current
        while isinstance(backing.base, np.ndarray):
            backing = backing.base
        assert backing.nbytes == current.nbytes
        assert len(backing.base) == current.nbytes
        with pytest.raises(ValueError):
            current.setflags(write=True)
        values = getattr(world, name).copy()
        values[1:] = ~values[1:] if values.dtype == bool else values[1:] + 1.0
        changes[name] = values
    changed_world = replace(world, **changes)
    for name, replacement in changes.items():
        np.testing.assert_array_equal(getattr(changed_world.frame(0), name), getattr(frame_before, name))
        np.testing.assert_array_equal(getattr(changed_world.frame(1), name), replacement[1])
    np.testing.assert_array_equal(changed_world.frame(0).rate_bps, frame_before.rate_bps)
    assert changed_world.frame(0).ordered_links('site-01') == frame_before.ordered_links('site-01')
    with pytest.raises(ValueError):
        frame_before.geometry.elevation_deg.setflags(write=True)
    with pytest.raises(TypeError):
        frame_before.geometry.site_index['site-01'] = 1


def test_rates_broadcast_over_sample_and_time_axes():
    resources = scenario_config('tiny').resources
    snr = np.broadcast_to([[10.0, 22.0], [10.0, 10.0]], (3, 2, 2))
    elevation = np.broadcast_to([[30.0, 60.0], [20.0, 90.0]], (3, 2, 2))
    rain = np.zeros((2, 3, 2))
    rain[1, 0, 0] = 3.0
    faults = np.array([[[False, True]], [[False, False]]])
    rate = compute_rate_bps(resources, snr, elevation, rain, faults)
    normal = resources.bandwidth_hz * math.log2(11.0)
    cap = 6.0 * resources.bandwidth_hz
    np.testing.assert_allclose(rate[0], np.broadcast_to([[normal, 0.0], [0.0, 0.0]], (3, 2, 2)))
    np.testing.assert_allclose(rate[1, 0], [[0.0, cap], [0.0, normal]])
    np.testing.assert_allclose(rate[1, 1], [[normal, cap], [0.0, normal]])
    np.testing.assert_allclose(compute_rate_bps(resources, snr[0], elevation[0], rain[1, 0], faults[1, 0]), rate[1, 0])


def test_arrival_totals_are_invariant_under_halving_the_microstep_even_at_a_shock_edge():
    def total(cfg):
        steps = round(cfg.duration_s / cfg.dt_sim)
        return build_world(cfg).arrival_rates_bps[:steps].sum(axis=0) * cfg.dt_sim

    cfg = scenario_config('tiny')
    nominal = np.array([[ue.traffic_profile.critical_bps, ue.traffic_profile.normal_bps] for ue in cfg.terminals])
    np.testing.assert_allclose(total(cfg), cfg.duration_s * nominal)
    shock = {'start_fraction': 0.4125, 'end_fraction': 0.6125, 'traffic_multiplier': 2.0,
             'rain_site_id': 'site-01', 'rain_attenuation_db': 8.0,
             'gateway_id': 'GW-North', 'gateway_capacity_bps': 500000.0}
    coarse = scenario_config('tiny', overrides={'scenario': shock})
    fine = scenario_config('tiny', overrides={'scenario': shock, 'dt_sim': 0.25})
    np.testing.assert_allclose(total(coarse), total(fine), rtol=1e-12)
    np.testing.assert_allclose(total(coarse)[:, 0], 24.0 * nominal[:, 0])
    world = build_world(coarse)
    assert world.frame(16).site_attenuation_db[0] == 0.0
    assert world.frame(17).site_attenuation_db[0] == 8.0
    assert world.frame(24).gateway_capacity('GW-North') == 500000.0
    assert world.frame(25).gateway_capacity('GW-North') == 700000.0


def test_cached_geometry_cannot_be_reused_for_a_changed_grid_or_damaged_contents(tmp_path):
    cfg = scenario_config('tiny')
    clean = build_world(cfg, cache_dir=tmp_path)
    (cache,) = tmp_path.glob('geometry-*.npz')
    with np.load(cache, allow_pickle=False) as data:
        forged = dict(data.items())
    forged['elevation_deg'][0, 0, 0] = -90.0
    np.savez(cache, **forged)
    repaired = build_world(cfg, cache_dir=tmp_path)
    assert repaired.frame(0).ordered_links('site-01') == clean.frame(0).ordered_links('site-01')
    with cache.open('wb') as stream:
        np.save(stream, np.array([123]))
    assert build_world(cfg, cache_dir=tmp_path).frame(0).ordered_links('site-01') == clean.frame(0).ordered_links('site-01')
    longer = build_world(scenario_config('tiny', overrides={'horizon_steps': 3}), cache_dir=tmp_path)
    assert longer.geometry.times_s[-1] - clean.geometry.times_s[-1] == cfg.dt_plan


@pytest.mark.parametrize('overrides', [
    {'orbit_dataset_id': 'frozen-norad'},
    {'orbit_dataset_id': 'synthetic', 'constellation': {'dataset_path': 'orbit.tle'}},
])
def test_tle_cannot_silently_fall_back_to_a_synthetic_orbit(overrides):
    with pytest.raises(ValueError, match='frozen TLE'):
        build_world(scenario_config('tiny', overrides=overrides))
