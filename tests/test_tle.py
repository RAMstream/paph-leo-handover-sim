from datetime import datetime, timedelta
from importlib.resources import files
from pathlib import Path
import shutil
import socket

import numpy as np
import pytest
from skyfield.api import EarthSatellite, load, wgs84

from paph.benchmark.cases import execute_case
from paph.config import scenario_config
from paph.environment.orbit import build_geometry
from paph.environment.tle import freeze_tle, load_dataset
from paph.environment.tle_geometry import Propagator
from paph.io import file_hash, read_json
from paph.simulation.artifacts import verify


SAMPLE = Path(__file__).resolve().parents[1] / 'data/fixtures/tle/skyfield.tle'
EAST = {'id': 'east', 'lat_deg': 39.9042, 'lon_deg': 116.4074}
WEST = {'id': 'west', 'lat_deg': 39.0, 'lon_deg': -107.0}


def _config(dataset=None, *, sites=(EAST,), **overrides):
    data = {'sites': list(sites), 'duration_s': 10., 'dt_sim': 5., 'horizon_steps': 1,
            'resources': {'min_elev_deg': 10., 'snr_threshold_db': -60., 'bandwidth_hz': 1.e9},
            **overrides}
    if dataset is not None:
        data.update(orbit_dataset_id=read_json(dataset)['dataset_id'], constellation={'dataset_path': dataset})
    return scenario_config('tiny', terminal_count=1, overrides=data)


@pytest.fixture(scope='module')
def dataset(tmp_path_factory):
    return freeze_tle(SAMPLE, tmp_path_factory.mktemp('tle'), _config(sites=(EAST, WEST)))


def _direct_look(record, origin, offsets, observer):
    ts = load.timescale(builtin=True)
    name, line1, line2 = record
    sat = EarthSatellite(line1, line2, name, ts)
    datetimes = [datetime.fromisoformat(origin) + timedelta(seconds=float(t)) for t in offsets]
    alt, _, distance = (sat - wgs84.latlon(observer.lat_deg, observer.lon_deg)).at(ts.from_datetimes(datetimes)).altaz()
    return alt.degrees, distance.km


def _block_network(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail('offline TLE propagation/verification attempted a network connection')
    monkeypatch.setattr(socket.socket, 'connect', denied)
    monkeypatch.setattr(socket, 'getaddrinfo', denied)


def test_geodetic_looks_match_skyfield_topocentric_altaz(monkeypatch):
    _block_network(monkeypatch)
    cfg = _config(sites=(EAST, WEST))
    record = SAMPLE.read_text().splitlines()[-3:]  # ISS from the Skyfield fixture
    t0 = '2018-05-15T14:50:00Z'
    offsets = np.array([-1200., 0., 0.5, 5400., 6090.5])
    el, km, gw_el, gw_km, errors = Propagator(t0, offsets, cfg.sites, cfg.gateways).looks(*record)
    assert not errors.any()
    for elevations, distances, observers in [(el, km, cfg.sites), (gw_el, gw_km, cfg.gateways)]:
        for i, observer in enumerate(observers):
            expected_el, expected_km = _direct_look(record, t0, offsets, observer)
            np.testing.assert_allclose(elevations[:, i], expected_el, atol=1e-8, rtol=0.)
            np.testing.assert_allclose(distances[:, i], expected_km, atol=1e-7, rtol=0.)


def _suborbital_record():
    # Published Vallado verification case MINOTAUR R/B: suborbital decay after 50 minutes.
    lines = files('sgp4').joinpath('SGP4-VER.TLE').read_text('ascii').splitlines()
    i = next(i for i, line in enumerate(lines) if line.startswith('1 28872U'))
    return 'MINOTAUR R/B', lines[i], lines[i + 1][:69]


def test_decay_error_rejects_even_finite_sgp4_positions():
    record = _suborbital_record()
    cfg = _config()
    t0 = '2005-11-29T00:28:58.939092Z'
    el, km, gw_el, gw_km, errors = Propagator(t0, np.array([0., 55. * 60]), cfg.sites, cfg.gateways).looks(*record)
    assert errors.tolist() == [False, True]
    for elev, slant in [(el, km), (gw_el, gw_km)]:
        assert np.isfinite(slant[0]).all()
        assert np.all(elev[1] < 0) and np.isposinf(slant[1]).all()


def test_failed_samples_count_even_when_the_only_satellite_is_trimmed(tmp_path):
    from paph.environment.scenario import build_world

    name, l1, l2 = _suborbital_record()
    ts = load.timescale(builtin=True)
    sat = EarthSatellite(l1, l2, name, ts)
    subpoint = wgs84.subpoint_of(sat.at(sat.epoch))
    site = {'id': 'near', 'lat_deg': float(subpoint.latitude.degrees), 'lon_deg': float(subpoint.longitude.degrees)}
    source = tmp_path / 'decay.tle'
    source.write_text(f'{name}\n{l1}\n{l2}\n', encoding='ascii')
    path = freeze_tle(source, tmp_path / 'freeze', _config(sites=(site,)))
    cfg = _config(path, sites=(site,), phase_s=-1200.)
    cache = tmp_path / 'cache'
    geometry = build_geometry(cfg, cache_dir=cache)
    t0 = datetime.fromisoformat(read_json(path)['t0_utc'])
    times = ts.from_datetimes([t0 + timedelta(seconds=t + cfg.phase_s) for t in geometry.times_s])
    invalid = [i for i, error in enumerate(sat.at(times).message) if error is not None]
    world = build_world(cfg, cache_dir=cache)
    assert invalid and world.geometry.propagation_error_count == len(invalid)
    assert world.geometry.full_sat_ids == ('28872',) and world.geometry.sat_ids == ()
    for tick in invalid:
        assert not world.frame(tick).ordered_links('near')


@pytest.mark.parametrize('phase', [-1200., -600., 0., 5400.])
def test_frozen_axis_is_stable_and_actual_looks_use_absolute_phase(dataset, phase):
    cfg = _config(dataset, phase_s=phase)
    manifest, records = load_dataset(dataset, cfg.orbit_dataset_id)
    geo = build_geometry(cfg)
    assert geo.full_sat_ids == tuple(manifest['sat_ids'])
    assert {'28868', '35812'} <= set(geo.full_sat_ids)
    assert '28868' not in geo.sat_ids  # western GEO is on the frozen axis but not visible from Beijing
    index = geo.sat_index['35812']
    assert geo.full_sat_ids[geo.sat_gather[index]] == '35812'
    record = records[manifest['sat_ids'].index('35812')]
    expected_el, expected_km = _direct_look(record, manifest['t0_utc'], phase + geo.times_s, cfg.sites[0])
    np.testing.assert_allclose(geo.elevation_deg[:, 0, index], expected_el, atol=1e-8, rtol=0.)
    np.testing.assert_allclose(geo.range_km[:, 0, index], expected_km, atol=1e-7, rtol=0.)


@pytest.mark.parametrize('phase', [-1205., 680., 800., 6080.])
def test_window_check_includes_forecast_tail_and_disallows_gap(dataset, phase):
    with pytest.raises(ValueError, match='frozen TLE windows'):
        build_geometry(_config(dataset, phase_s=phase))


@pytest.mark.parametrize('key', ['raw', 'selected'])
def test_cached_orbit_rejects_missing_or_rehashed_inputs_after_relocation(dataset, tmp_path, key):
    cache = tmp_path / 'cache'
    original = build_geometry(_config(dataset), cache_dir=cache)
    directory = shutil.copytree(dataset.parent, tmp_path / 'relocated')
    copy = directory / dataset.name
    cfg = _config(copy)
    moved = build_geometry(cfg, cache_dir=cache)
    assert moved.orbit_fingerprint == original.orbit_fingerprint and len(list(cache.iterdir())) == 1
    item = directory / read_json(copy)['artifacts'][key]['path']
    with item.open('ab') as stream:
        stream.write(b'\n')  # same orbital records, different exact input bytes
    with pytest.raises(ValueError, match='hash mismatch'):
        build_geometry(cfg, cache_dir=cache)
    item.unlink()
    with pytest.raises(FileNotFoundError):
        build_geometry(cfg, cache_dir=cache)


def test_offline_replay_uses_bundled_verified_elements(dataset, tmp_path, monkeypatch):
    _block_network(monkeypatch)
    external = shutil.copytree(dataset.parent, tmp_path / 'source')
    dest = tmp_path / 'run'
    run = execute_case(_config(external / dataset.name), ['strongest_signal'], dest)
    assert run['status'] == 'succeeded' and run['propagation_error_count'] == 0
    archived = dest / read_json(dest / run['config'])['constellation']['dataset_path']
    manifests = read_json(archived)
    for entry in manifests['artifacts'].values():
        assert file_hash(archived.parent / entry['path']) == entry['sha256']
    assert manifests['artifacts']['raw']['sha256'] == file_hash(SAMPLE)
    shutil.rmtree(external)
    moved = dest.rename(tmp_path / 'published')
    report = verify(moved, rerun=True)
    assert report['status'] == 'succeeded' and report['rerun'] and report['policy_count'] == 1
