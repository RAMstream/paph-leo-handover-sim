"""Public site-level geometry for Walker, fixture, and frozen TLE orbits."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import MappingProxyType
from zipfile import BadZipFile

import numpy as np

from paph.config import ExperimentConfig
from paph.environment.channel import clear_sky_snr_db

EARTH_RADIUS_KM = 6371.0
MU_EARTH_KM3_S2 = 398600.4418
OMEGA_EARTH_RAD_S = 7.2921159e-5
SPEED_OF_LIGHT_KM_S = 299792.458
_FEEDER_MIN_ELEV_DEG = 15.0
_CACHE_VERSION = 1
_GEOMETRY_ARRAYS = (
    'times_s', 'sat_gather', 'elevation_deg', 'rem_vis_s', 'clear_snr_db',
    'range_km', 'user_delay_ms', 'feeder_delay_ms',
)
_CACHE_ARRAYS = (*_GEOMETRY_ARRAYS, 'propagation_error_count')


def _freeze_array(array: np.ndarray, *, detach: bool = False) -> np.ndarray:
    """Detach from mutable storage, with immutable backing even for NumPy views."""
    if not detach:
        base = array.base
        while isinstance(base, np.ndarray):
            base = base.base
        if isinstance(base, bytes):
            return array
    return np.frombuffer(array.tobytes(), dtype=array.dtype).reshape(array.shape)


def _index(ids: tuple[str, ...]) -> Mapping[str, int]:
    return MappingProxyType({identity: i for i, identity in enumerate(ids)})


@dataclass(frozen=True, slots=True, eq=False)
class OrbitGeometry:
    times_s: np.ndarray                         # [microstep]
    dt_sim: float
    site_ids: tuple[str, ...]
    sat_ids: tuple[str, ...]                     # compact axis, visible at any site
    full_sat_ids: tuple[str, ...]                # stable telemetry axis
    gateway_ids: tuple[str, ...]
    sat_gather: np.ndarray                      # compact → full satellite index
    elevation_deg: np.ndarray                   # [microstep, site, sat]
    rem_vis_s: np.ndarray                       # [microstep, site, sat], access geometry only
    clear_snr_db: np.ndarray                    # [microstep, site, sat]
    range_km: np.ndarray                        # [microstep, site, sat]
    user_delay_ms: np.ndarray                   # [microstep, site, sat]
    feeder_delay_ms: np.ndarray                 # [microstep, sat, gateway], includes terrestrial delay
    orbit_fingerprint: str = ''                # source/model only, independent of the time window
    propagation_error_count: int = 0           # failed satellite samples on the full frozen axis
    site_index: Mapping[str, int] = field(init=False, repr=False)
    sat_index: Mapping[str, int] = field(init=False, repr=False)
    full_sat_index: Mapping[str, int] = field(init=False, repr=False)
    gateway_index: Mapping[str, int] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        for name in _GEOMETRY_ARRAYS:
            object.__setattr__(self, name, _freeze_array(getattr(self, name)))
        object.__setattr__(self, 'site_index', _index(self.site_ids))
        object.__setattr__(self, 'sat_index', _index(self.sat_ids))
        object.__setattr__(self, 'full_sat_index', _index(self.full_sat_ids))
        object.__setattr__(self, 'gateway_index', _index(self.gateway_ids))


def _walker_ids(planes: int, slots: int) -> tuple[str, ...]:
    return tuple(f'LEO-P{p:02d}-S{s:02d}' for p in range(planes) for s in range(slots))


def _end_tick(cfg: ExperimentConfig) -> int:
    step = Fraction(str(cfg.dt_sim))
    scoring_ticks = Fraction(str(cfg.duration_s)) // step
    tail_s = cfg.horizon_steps * Fraction(str(cfg.dt_plan)) + Fraction(str(cfg.execution.confirm_delay_s))
    return scoring_ticks + math.ceil(tail_s / step)


def _walker_positions(cfg: ExperimentConfig, times_s: np.ndarray) -> tuple[np.ndarray, float]:
    constellation = cfg.constellation
    planes, slots = constellation.num_planes, constellation.sats_per_plane
    radius = EARTH_RADIUS_KM + constellation.altitude_km
    inclination = math.radians(constellation.inclination_deg)
    omega = math.sqrt(MU_EARTH_KM3_S2 / radius**3)

    plane = np.repeat(np.arange(planes), slots)
    slot = np.tile(np.arange(slots), planes)
    t = (times_s + cfg.phase_s)[:, None]
    u = math.tau * (slot / slots + plane / (planes * slots)) + omega * t
    # Subtract the inertial-to-Earth-fixed rotation from each plane's node angle.
    node = math.tau * plane / planes - OMEGA_EARTH_RAD_S * t
    cos_u, sin_u = np.cos(u), np.sin(u)
    cos_node, sin_node = np.cos(node), np.sin(node)
    in_plane_y = math.cos(inclination) * sin_u
    positions = np.empty((*u.shape, 3), dtype=np.float64)
    positions[..., 0] = radius * (cos_node * cos_u - sin_node * in_plane_y)
    positions[..., 1] = radius * (sin_node * cos_u + cos_node * in_plane_y)
    positions[..., 2] = radius * math.sin(inclination) * sin_u
    return positions, radius


def _ground_look(
    positions: np.ndarray, radius: float, lat_deg: float, lon_deg: float,
) -> tuple[np.ndarray, np.ndarray]:
    latitude, longitude = math.radians(lat_deg), math.radians(lon_deg)
    up = np.array([math.cos(latitude) * math.cos(longitude),
                   math.cos(latitude) * math.sin(longitude), math.sin(latitude)])
    projection = positions @ up
    # Both ground and orbit are spherical; no [microstep, sat, 3] LOS temporary.
    distance = np.sqrt((radius - EARTH_RADIUS_KM)**2 + 2.0 * EARTH_RADIUS_KM * (radius - projection))
    elevation = np.degrees(np.arcsin(np.clip((projection - EARTH_RADIUS_KM) / distance, -1.0, 1.0)))
    return elevation, distance


def _walker_look(cfg: ExperimentConfig, times_s: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    positions, radius = _walker_positions(cfg, times_s)
    elevation = np.empty((len(times_s), len(cfg.sites), positions.shape[1]), dtype=np.float64)
    distance = np.empty_like(elevation)
    visible = np.zeros(positions.shape[1], dtype=bool)
    for i, site in enumerate(cfg.sites):
        elevation[:, i, :], distance[:, i, :] = _ground_look(positions, radius, site.lat_deg, site.lon_deg)
        visible |= np.any(elevation[:, i, :] >= cfg.resources.min_elev_deg, axis=0)
    gather = np.flatnonzero(visible)
    # Compact only the geometric axis; all telemetry uses the complete Walker axis.
    if len(gather) != len(visible):
        positions = np.take(positions, gather, axis=1)
        elevation = np.take(elevation, gather, axis=2)
        distance = np.take(distance, gather, axis=2)
    feeder = np.empty((len(times_s), len(gather), len(cfg.gateways)), dtype=np.float64)
    for i, gateway in enumerate(cfg.gateways):
        el, km = _ground_look(positions, radius, gateway.lat_deg, gateway.lon_deg)
        feeder[..., i] = np.where(el >= _FEEDER_MIN_ELEV_DEG,
                                  km * (1000.0 / SPEED_OF_LIGHT_KM_S) + gateway.base_terrestrial_ms, np.inf)
    return elevation, distance, feeder, gather


def _fixture_look(cfg: ExperimentConfig, times_s: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """A small fixed look table: constrained sites, alternate outlets, and a common outage."""
    shape = (len(times_s), len(cfg.sites), 2)
    elevation = np.full(shape, -10.0)
    elevation[..., 0] = 57.0
    elevation[:, 0, 0] = 62.0
    elevation[:, 0, 1] = 49.0
    elevation[(times_s >= 12.0) & (times_s < 14.0)] = -10.0
    distance = np.where(elevation < 0.0, 3600.0, np.where(elevation >= 55.0, 650.0, 740.0))
    feeder = np.full((len(times_s), 2, len(cfg.gateways)), np.inf)
    for i, gateway in enumerate(cfg.gateways):
        feeder[:, 0, i] = 640.0 * (1000.0 / SPEED_OF_LIGHT_KM_S) + gateway.base_terrestrial_ms
    feeder[:, 1, 0] = 750.0 * (1000.0 / SPEED_OF_LIGHT_KM_S) + cfg.gateways[0].base_terrestrial_ms
    gather = np.flatnonzero(np.any(elevation >= cfg.resources.min_elev_deg, axis=(0, 1)))
    if len(gather) != 2:
        elevation, distance, feeder = elevation[..., gather], distance[..., gather], feeder[:, gather, :]
    return elevation, distance, feeder, gather


def validate_tle_domain(cfg: ExperimentConfig, manifest: dict) -> None:
    start = Fraction(str(cfg.phase_s))
    step = Fraction(str(cfg.dt_sim))
    end = start + _end_tick(cfg) * step
    window_start = next((lo for lo, hi in manifest['valid_windows_s'] if lo <= start <= end <= hi), None)
    if window_start is None:
        raise ValueError('requested geometry, including forecast tail, is outside the frozen TLE windows')
    frozen_step = Fraction(str(manifest['dt_sim_s']))
    if (start - Fraction(str(window_start))) % frozen_step or step % frozen_step:
        raise ValueError('requested geometry is not on the frozen TLE sampling grid')
    sites = {(s['id'], s['lat_deg'], s['lon_deg']) for s in manifest['sites']}
    if (any((s.id, s.lat_deg, s.lon_deg) not in sites for s in cfg.sites)
            or cfg.resources.min_elev_deg < manifest['min_elev_deg']):
        raise ValueError('requested sites or elevation mask are outside the frozen TLE selection')


def _tle_look(cfg: ExperimentConfig, times_s: np.ndarray, dataset: tuple[dict, list]):
    from paph.environment.tle_geometry import Propagator

    manifest, records = dataset
    propagate = Propagator(manifest['t0_utc'], times_s + cfg.phase_s, cfg.sites, cfg.gateways)
    base_ms = np.array([g.base_terrestrial_ms for g in cfg.gateways])
    elevations, distances, feeders, indices = [], [], [], []
    failures = 0
    for i, record in enumerate(records):
        el, km, gw_el, gw_km, errors = propagate.looks(*record)
        failures += int(np.count_nonzero(errors))
        if np.any(el >= cfg.resources.min_elev_deg):
            indices.append(i)
            elevations.append(el)
            distances.append(km)
            feeders.append(np.where(gw_el >= _FEEDER_MIN_ELEV_DEG,
                                    gw_km * (1000.0 / SPEED_OF_LIGHT_KM_S) + base_ms, np.inf))
    if indices:
        elevation = np.stack(elevations, axis=-1)
        distance = np.stack(distances, axis=-1)
        feeder = np.stack(feeders, axis=1)
    else:
        elevation = np.empty((len(times_s), len(cfg.sites), 0))
        distance = np.empty_like(elevation)
        feeder = np.empty((len(times_s), 0, len(cfg.gateways)))
    return elevation, distance, feeder, np.array(indices, dtype=np.intp), failures


def _geometry_arrays(cfg: ExperimentConfig, dataset: tuple[dict, list] | None) -> dict[str, np.ndarray]:
    times = np.arange(_end_tick(cfg) + 1, dtype=np.float64) * cfg.dt_sim
    failures = 0
    if dataset is None:
        look = _fixture_look if cfg.orbit_dataset_id == 'fixture' else _walker_look
        elevation, distance, feeder, gather = look(cfg, times)
    else:
        elevation, distance, feeder, gather, failures = _tle_look(cfg, times, dataset)
    visible = elevation >= cfg.resources.min_elev_deg
    rem_vis = np.empty(elevation.shape, dtype=np.float64)
    remaining = np.zeros(elevation.shape[1:], dtype=np.int64)
    for tick in range(len(times) - 1, -1, -1):
        remaining += 1
        remaining *= visible[tick]
        rem_vis[tick] = remaining * cfg.dt_sim
    return {
        'times_s': times,
        'sat_gather': gather,
        'elevation_deg': elevation,
        'rem_vis_s': rem_vis,
        'clear_snr_db': clear_sky_snr_db(elevation, distance),
        'range_km': distance,
        'user_delay_ms': np.where(visible, distance * (1000.0 / SPEED_OF_LIGHT_KM_S), np.inf),
        'feeder_delay_ms': feeder,
        'propagation_error_count': np.array(failures, dtype=np.int64),
    }


def _cache_key(cfg: ExperimentConfig, orbit_fingerprint: str) -> str:
    # Only public geometry inputs belong in this cache, not demand, fault events, or seed.
    key = (
        orbit_fingerprint,
        cfg.phase_s, cfg.duration_s, cfg.dt_sim, cfg.dt_plan, cfg.horizon_steps,
        cfg.execution.confirm_delay_s, cfg.resources.min_elev_deg,
        [(s.id, s.lat_deg, s.lon_deg) for s in cfg.sites],
        [(g.id, g.lat_deg, g.lon_deg, g.base_terrestrial_ms) for g in cfg.gateways],
    )
    return hashlib.sha256(json.dumps(key, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _arrays_hash(arrays: dict[str, np.ndarray]) -> str:
    digest = hashlib.sha256()
    for name in _CACHE_ARRAYS:
        array = arrays[name]
        digest.update(f'{name} {array.dtype.str} {array.shape}\n'.encode())
        if array.size:
            digest.update(memoryview(np.ascontiguousarray(array)).cast('B'))
    return digest.hexdigest()


def _read_cache(path: Path, key: str) -> dict[str, np.ndarray] | None:
    try:
        loaded = np.load(path, allow_pickle=False)
        if isinstance(loaded, np.ndarray):
            return None
        with loaded as data:
            if set(data.files) != {*_CACHE_ARRAYS, 'key', 'sha256'} or data['key'].item() != key:
                return None
            arrays = {name: data[name] for name in _CACHE_ARRAYS}
            if _arrays_hash(arrays) == data['sha256'].item():
                return arrays
    except (OSError, ValueError, EOFError, BadZipFile):
        pass  # A missing or damaged entry is rebuilt rather than used.
    return None


def _write_cache(path: Path, key: str, arrays: dict[str, np.ndarray]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix='.npz', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            np.savez(stream, **arrays, key=key, sha256=_arrays_hash(arrays))
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def build_geometry(cfg: ExperimentConfig, *, cache_dir: Path | None = None) -> OrbitGeometry:
    dataset = None
    path = cfg.constellation.dataset_path
    if cfg.orbit_dataset_id in {'synthetic', 'fixture'}:
        if path is not None:
            raise ValueError('a frozen TLE manifest requires its own orbit_dataset_id')
        if cfg.orbit_dataset_id == 'fixture':
            full_ids = _walker_ids(1, 2)
        else:
            full_ids = _walker_ids(cfg.constellation.num_planes, cfg.constellation.sats_per_plane)
        source = (_CACHE_VERSION, cfg.orbit_dataset_id,
                  cfg.constellation.model_dump(mode='json') if cfg.orbit_dataset_id == 'synthetic' else None)
    else:
        if path is None:
            raise ValueError('a frozen TLE orbit requires constellation.dataset_path')
        from importlib.metadata import version
        from paph.environment.tle import load_dataset

        # Verify the exact inputs before any cache lookup, including on replay.
        dataset = load_dataset(path, cfg.orbit_dataset_id)
        manifest, _ = dataset
        validate_tle_domain(cfg, manifest)
        full_ids = tuple(manifest['sat_ids'])
        source = (_CACHE_VERSION, cfg.orbit_dataset_id, manifest['t0_utc'],
                  manifest['artifacts']['raw']['sha256'], manifest['artifacts']['selected']['sha256'],
                  version('skyfield'), version('sgp4'))
    orbit_fingerprint = hashlib.sha256(json.dumps(source, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if cache_dir is None:
        arrays = _geometry_arrays(cfg, dataset)
    else:
        key = _cache_key(cfg, orbit_fingerprint)
        path = Path(cache_dir) / f'geometry-{key}.npz'
        arrays = _read_cache(path, key)
        if arrays is None:
            arrays = _geometry_arrays(cfg, dataset)
            _write_cache(path, key, arrays)
    return OrbitGeometry(
        dt_sim=cfg.dt_sim,
        site_ids=tuple(site.id for site in cfg.sites),
        sat_ids=tuple(full_ids[i] for i in arrays['sat_gather']),
        full_sat_ids=full_ids,
        gateway_ids=tuple(gateway.id for gateway in cfg.gateways),
        orbit_fingerprint=orbit_fingerprint,
        propagation_error_count=int(arrays.pop('propagation_error_count')),
        **arrays,
    )
