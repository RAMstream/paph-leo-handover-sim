"""Seeded exogenous worlds and detached, current-only controller observations."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
import hashlib
import math
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from paph.config import ExperimentConfig, ResourceConfig
from paph.environment.channel import compute_rate_bps
from paph.environment.orbit import OrbitGeometry, _freeze_array, _index, build_geometry
from paph.simulation.types import Link

if TYPE_CHECKING:
    from paph.planning.calibration import FrozenCalibration

# These stream numbers are part of the exogenous input model.
_LOAD, _ATTENUATION, _SATELLITE_FAULT, _GATEWAY_FAULT, _ARRIVALS = range(5)
_FRAME_ARRAYS = ("background_load", "site_attenuation_db", "satellite_fault", "gateway_fault", "gateway_capacity_bps")


@dataclass(frozen=True, slots=True, eq=False)
class PhysicalFrame:
    tick: int
    time_s: float
    geometry: OrbitGeometry
    background_load: np.ndarray                 # [full_sat]
    site_attenuation_db: np.ndarray             # [site], zenith dB
    satellite_fault: np.ndarray                 # [full_sat]
    gateway_fault: np.ndarray                   # [gateway]
    gateway_capacity_bps: np.ndarray            # [gateway], before hard faults
    rate_bps: np.ndarray                        # [site, compact_sat], access only

    def __post_init__(self) -> None:
        for name in _FRAME_ARRAYS:
            # A NumPy row view exposes its backing history via .base, even when read-only.
            object.__setattr__(self, name, _freeze_array(getattr(self, name), detach=True))
        object.__setattr__(self, 'rate_bps', _freeze_array(self.rate_bps))

    def _path_indices(self, site_id: str, link: Link) -> tuple[int, int, int] | None:
        geometry = self.geometry
        site = geometry.site_index.get(site_id)
        sat = geometry.sat_index.get(link.sat_id)
        gateway = geometry.gateway_index.get(link.gateway_id)
        if site is None or sat is None or gateway is None:
            return None
        if (self.rate_bps[site, sat] <= 0.0 or self.gateway_fault[gateway]
                or not math.isfinite(geometry.feeder_delay_ms[self.tick, sat, gateway])):
            return None
        return site, sat, gateway

    def rate(self, site_id: str, link: Link) -> float:
        """Physical full-airtime rate; shared capacity is accounted for separately."""
        indices = self._path_indices(site_id, link)
        return 0.0 if indices is None else float(self.rate_bps[indices[0], indices[1]])

    def delay_ms(self, site_id: str, link: Link) -> float:
        """One-way propagation and terrestrial delay, before actual queue waiting."""
        indices = self._path_indices(site_id, link)
        if indices is None:
            return math.inf
        site, sat, gateway = indices
        geometry = self.geometry
        return float(geometry.user_delay_ms[self.tick, site, sat] + geometry.feeder_delay_ms[self.tick, sat, gateway])

    def sat_airtime_fraction(self, sat_id: str) -> float:
        sat = self.geometry.full_sat_index.get(sat_id)
        return 0.0 if sat is None or self.satellite_fault[sat] else 1.0 - float(self.background_load[sat])

    def gateway_capacity(self, gateway_id: str) -> float:
        gateway = self.geometry.gateway_index.get(gateway_id)
        return 0.0 if gateway is None or self.gateway_fault[gateway] else float(self.gateway_capacity_bps[gateway])

    def ordered_links(self, site_id: str) -> tuple[Link, ...]:
        """All physically viable outlets, ordered by one-way delay and then stable IDs."""
        geometry = self.geometry
        site = geometry.site_index.get(site_id)
        if site is None:
            return ()
        user_delay = geometry.user_delay_ms[self.tick, site]
        feeder_delay = geometry.feeder_delay_ms[self.tick]
        gateways = np.flatnonzero(~self.gateway_fault)
        paths = []
        for sat in np.flatnonzero(self.rate_bps[site] > 0.0):
            for gateway in gateways:
                if math.isfinite(feeder_delay[sat, gateway]):
                    paths.append((user_delay[sat] + feeder_delay[sat, gateway],
                                  geometry.sat_ids[sat], geometry.gateway_ids[gateway]))
        paths.sort()
        return tuple(Link(sat, gateway) for _, sat, gateway in paths)


@dataclass(frozen=True, slots=True, eq=False)
class ScenarioWorld:
    geometry: OrbitGeometry
    seed: int
    background_load: np.ndarray                 # [microstep, full_sat]
    site_attenuation_db: np.ndarray             # [microstep, site], zenith dB
    satellite_fault: np.ndarray                 # [microstep, full_sat]
    gateway_fault: np.ndarray                   # [microstep, gateway]
    gateway_capacity_bps: np.ndarray            # [microstep, gateway]
    arrival_rates_bps: np.ndarray               # [microstep, terminal, (critical, normal)]
    terminal_ids: tuple[str, ...]
    resources: ResourceConfig
    calibration: FrozenCalibration | None = None
    terminal_index: Mapping[str, int] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        for name in (*_FRAME_ARRAYS, 'arrival_rates_bps'):
            object.__setattr__(self, name, _freeze_array(getattr(self, name)))
        object.__setattr__(self, 'terminal_index', _index(self.terminal_ids))

    def frame(self, tick: int) -> PhysicalFrame:
        geometry = self.geometry
        if not 0 <= tick < len(geometry.times_s):
            raise IndexError(f'physical tick out of range: {tick}')
        attenuation = self.site_attenuation_db[tick]
        fault = self.satellite_fault[tick]
        return PhysicalFrame(
            tick=tick,
            time_s=float(geometry.times_s[tick]),
            geometry=geometry,
            background_load=self.background_load[tick],
            site_attenuation_db=attenuation,
            satellite_fault=fault,
            gateway_fault=self.gateway_fault[tick],
            gateway_capacity_bps=self.gateway_capacity_bps[tick],
            rate_bps=compute_rate_bps(self.resources, geometry.clear_snr_db[tick], geometry.elevation_deg[tick],
                                      attenuation, fault[geometry.sat_gather]),
        )


def _rng(seed: int, stream: int, identity: str) -> np.random.Generator:
    entity = int.from_bytes(hashlib.blake2b(identity.encode('utf-8'), digest_size=16).digest(), 'little')
    return np.random.default_rng(np.random.SeedSequence((seed, stream, entity)))


def _background_load(seed: int, geometry: OrbitGeometry) -> np.ndarray:
    times = geometry.times_s
    sat_ids = geometry.full_sat_ids
    load = np.empty((len(times), len(sat_ids)), dtype=np.float64)
    mean = np.empty(len(sat_ids), dtype=np.float64)
    phase = np.empty_like(mean)
    for sat, identity in enumerate(sat_ids):
        rng = _rng(seed, _LOAD, identity)
        mean[sat] = rng.uniform(0.22, 0.76)
        phase[sat] = rng.uniform(0.0, math.tau)
        # Draw one time series per identity so changing the axis width or tail cannot shift it.
        load[:, sat] = rng.standard_normal(len(times))
    phi_ref = 0.82  # autocorrelation at a physical lag of 5 s, not a planner parameter
    phi = phi_ref ** (geometry.dt_sim / 5.0)
    innovation_scale = 0.075 * math.sqrt((1.0 - phi**2) / (1.0 - phi_ref**2))
    load[0] = np.clip(mean + 0.06 * load[0], 0.08, 0.88)
    for tick in range(1, len(times)):
        target = mean + 0.05 * np.sin(math.tau / 600.0 * times[tick] + phase)
        load[tick] = np.clip(target + phi * (load[tick - 1] - target) + innovation_scale * load[tick], 0.05, 0.98)
    return load


def _event_windows(
    rng: np.random.Generator, times: np.ndarray, mean_gap_s: float, duration_s: tuple[float, float],
) -> Iterator[tuple[slice, float]]:
    """Nonoverlapping continuous-time events; marks and times share each identity's stream."""
    stop = 0.0
    while True:
        start = stop + rng.exponential(mean_gap_s)
        if start > times[-1]:
            break
        stop = start + rng.uniform(*duration_s)
        mark = rng.random()
        lo, hi = times.searchsorted((start, stop))
        yield slice(lo, hi), mark


def _faults(
    seed: int,
    stream: int,
    times: np.ndarray,
    identities: tuple[str, ...],
    mean_gap_s: float,
    duration_s: tuple[float, float],
) -> np.ndarray:
    result = np.zeros((len(times), len(identities)), dtype=bool)
    for index, identity in enumerate(identities):
        for window, _ in _event_windows(_rng(seed, stream, identity), times, mean_gap_s, duration_s):
            result[window, index] = True
    return result


def _arrival_rates(
    cfg: ExperimentConfig, times: np.ndarray, event_start_s: float, event_end_s: float,
) -> np.ndarray:
    edges = np.arange(len(times) + 1, dtype=np.float64) * cfg.dt_sim
    second = edges.astype(np.int64)
    fraction = edges - second
    triangular = np.minimum(fraction, 1.0 - fraction)
    multiplier = cfg.scenario.traffic_multiplier - 1.0
    if multiplier != 0.0:
        event_edges = np.clip(edges, event_start_s, event_end_s)
        event_second = event_edges.astype(np.int64)
        event_fraction = event_edges - event_second
        event_triangular = np.minimum(event_fraction, 1.0 - event_fraction)
        critical_factor = 1.0 + multiplier * np.diff(event_edges) / cfg.dt_sim
    else:
        critical_factor = 1.0

    rates = np.empty((len(times), len(cfg.terminals), 2), dtype=np.float64)
    for terminal, config in enumerate(cfg.terminals):
        # The two half-seconds differ by equal/opposite amounts. A whole second still
        # contains the exact configured nominal bits, regardless of the microstep size.
        bursts = _rng(cfg.seed, _ARRIVALS, config.id).uniform(-0.10, 0.10, size=second[-1] + 1)
        normal_extra_s = np.diff(bursts[second] * triangular)
        if multiplier != 0.0:
            normal_extra_s += multiplier * np.diff(bursts[event_second] * event_triangular)
        rates[:, terminal, 0] = config.traffic_profile.critical_bps * critical_factor
        rates[:, terminal, 1] = config.traffic_profile.normal_bps * (critical_factor + normal_extra_s / cfg.dt_sim)
    return rates


def build_world(cfg: ExperimentConfig, *, cache_dir: Path | None = None) -> ScenarioWorld:
    """Generate and freeze a common world before any selector runs."""
    geometry = build_geometry(cfg, cache_dir=cache_dir)
    times = geometry.times_s
    attenuation = np.zeros((len(times), len(geometry.site_ids)), dtype=np.float64)
    # The fixture's fixed geometry isolates capacity and handover behavior. It has no
    # spontaneous weather or hard faults; scenarios can still impose rain/capacity shocks.
    if cfg.orbit_dataset_id == 'fixture':
        satellite_fault = np.zeros((len(times), len(geometry.full_sat_ids)), dtype=bool)
        gateway_fault = np.zeros((len(times), len(geometry.gateway_ids)), dtype=bool)
    else:
        for site, identity in enumerate(geometry.site_ids):
            for window, mark in _event_windows(_rng(cfg.seed, _ATTENUATION, identity), times, 150.0, (5.0, 18.0)):
                attenuation[window, site] = 0.2 + mark
        satellite_fault = _faults(cfg.seed, _SATELLITE_FAULT, times, geometry.full_sat_ids, 240.0, (1.0, 4.0))
        gateway_fault = _faults(cfg.seed, _GATEWAY_FAULT, times, geometry.gateway_ids, 420.0, (1.5, 4.0))
    capacity = np.broadcast_to([gateway.capacity_bps for gateway in cfg.gateways], gateway_fault.shape)
    scenario = cfg.scenario
    duration = Fraction(str(cfg.duration_s))
    start = duration * Fraction(str(scenario.start_fraction))
    end = duration * Fraction(str(scenario.end_fraction))
    step = Fraction(str(cfg.dt_sim))
    event = slice(math.ceil(start / step), math.ceil(end / step))
    if scenario.rain_site_id is not None:
        attenuation[event, geometry.site_index[scenario.rain_site_id]] += scenario.rain_attenuation_db
    if scenario.gateway_id is not None:
        capacity = capacity.copy()
        capacity[event, geometry.gateway_index[scenario.gateway_id]] = scenario.gateway_capacity_bps
    return ScenarioWorld(
        geometry=geometry,
        seed=cfg.seed,
        background_load=_background_load(cfg.seed, geometry),
        site_attenuation_db=attenuation,
        satellite_fault=satellite_fault,
        gateway_fault=gateway_fault,
        gateway_capacity_bps=capacity,
        arrival_rates_bps=_arrival_rates(cfg, times, float(start), float(end)),
        terminal_ids=tuple(terminal.id for terminal in cfg.terminals),
        resources=cfg.resources,
    )
