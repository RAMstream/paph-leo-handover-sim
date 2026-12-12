"""Causal point and joint sample forecasts on the physical microstep grid."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np

from paph.config import SelectorConfig
from paph.environment.channel import compute_rate_bps
from paph.environment.orbit import OrbitGeometry
from paph.environment.scenario import PhysicalFrame
from paph.planning.calibration import ARPrior, CalibrationKey, FrozenCalibration
from paph.simulation.types import DecisionSnapshot, ForecastView, Link

_EWMA_ALPHA = 0.25
_SAMPLE_COUNT = 32
_ONLINE_BLOCK_LIMIT = 256


@dataclass(frozen=True, slots=True)
class ObservationInfo:
    standardized_deviations: Mapping[str, float]


class _ARState:
    def __init__(self, prior: ARPrior | None, width: int, dt_sim: float, ceiling: float) -> None:
        self.mean = None if prior is None else prior.mean.copy()
        # A public physical half-life for the uncalibrated point predictor, not a world parameter.
        self.phi = np.full(width, 0.5 ** (dt_sim / 5.0)) if prior is None else prior.phi
        self.variance = None if prior is None else prior.innovation_scale**2
        self.issued: np.ndarray | None = None
        self.ceiling = ceiling

    def residual(self, observed: np.ndarray) -> np.ndarray:
        return observed - self.issued

    def update(self, observed: np.ndarray, residual: np.ndarray | None) -> None:
        if residual is not None:
            squared = residual**2
            self.variance = (squared if self.variance is None else
                             (1 - _EWMA_ALPHA) * self.variance + _EWMA_ALPHA * squared)
        if self.mean is None:
            self.mean = observed.copy()
        else:
            self.mean += _EWMA_ALPHA * (observed - self.mean)
        # This issued forecast can be scored only at the immediately following microstep.
        self.issued = self.mean + self.phi * (observed - self.mean)

    def deviation(self, residual: np.ndarray, index: int) -> float:
        if self.variance is None:
            return 0.0
        return abs(float(residual[index])) / max(1e-6, float(np.sqrt(self.variance[index])))

    def point(
        self, current: np.ndarray, offsets: np.ndarray, gather: np.ndarray | slice,
    ) -> np.ndarray:
        mean = self.mean[gather]
        point = mean + np.power(self.phi[gather], offsets) * (current - mean)
        point[0] = current
        return point

    def recurse(self, samples: np.ndarray, gather: np.ndarray | slice) -> None:
        """Replace innovations after row zero by the corresponding perturbed AR states."""
        mean = self.mean[gather]
        phi = self.phi[gather]
        for i in range(1, samples.shape[1]):
            state = samples[:, i]
            state += mean + phi * (samples[:, i - 1] - mean)
            np.clip(state, 0.0, self.ceiling, out=state)


class RollingPredictor:
    """Observe full-axis telemetry; only forecasts and sampled recursion are compacted."""

    def __init__(self, geometry: OrbitGeometry, calibration: FrozenCalibration | None, cfg: SelectorConfig) -> None:
        key = CalibrationKey.from_geometry(geometry, cfg)
        if calibration is not None:
            calibration.key.require_match(key)
        self.geometry = geometry
        self.calibration = calibration
        self.cfg = cfg
        self.step_ticks = round(cfg.dt_plan / cfg.dt_sim)
        self._block_ticks = key.block_ticks
        self._load = _ARState(None if calibration is None else calibration.priors.load,
                              len(geometry.full_sat_ids), cfg.dt_sim, 1.0)
        self._attenuation = _ARState(None if calibration is None else calibration.priors.attenuation,
                                     len(geometry.site_ids), cfg.dt_sim, np.inf)
        self._frame: PhysicalFrame | None = None
        self._decision_index = 0
        self._mature: deque[tuple[np.ndarray, np.ndarray]] = deque(maxlen=_ONLINE_BLOCK_LIMIT)
        self._partial: tuple[np.ndarray, np.ndarray] | None = None
        self._partial_rows = 0

    @property
    def mature_block_count(self) -> int:
        return len(self._mature)

    def _record(self, load_error: np.ndarray, attenuation_error: np.ndarray) -> None:
        if self._partial is None:
            self._partial = (np.empty((self._block_ticks, load_error.size), dtype=np.float32),
                             np.empty((self._block_ticks, attenuation_error.size), dtype=np.float32))
        self._partial[0][self._partial_rows] = load_error
        self._partial[1][self._partial_rows] = attenuation_error
        self._partial_rows += 1
        if self._partial_rows == self._block_ticks:
            self._mature.append(self._partial)
            self._partial = None
            self._partial_rows = 0

    def observe(self, snapshot: DecisionSnapshot) -> ObservationInfo:
        """Observe an existing decision snapshot, including its settled associations."""
        if snapshot.frame.tick != snapshot.tick:
            raise ValueError('observation tick or geometry does not match the predictor')
        associations = ((ue.id, ue.site_id, ue.active) for ue in snapshot.terminals)
        return self.observe_frame(snapshot.frame, snapshot.decision_index, associations)

    def observe_frame(
        self, frame: PhysicalFrame, decision_index: int, associations: Iterable[tuple[str, str, Link | None]],
    ) -> ObservationInfo:
        """Score the previously issued one-tick forecasts, then assimilate this frame.

        Called on every physical microstep before evaluating the common decision trigger.
        On a gap the stale forecast is not scored and a partial innovation block is dropped.
        """
        if frame.geometry is not self.geometry:
            raise ValueError('observation tick or geometry does not match the predictor')
        previous = self._frame
        if previous is not None and frame.tick <= previous.tick:
            raise ValueError('predictor observations must be strictly increasing')

        deviations: dict[str, float] = {}
        load_error = attenuation_error = None
        if previous is not None and frame.tick == previous.tick + 1:
            load_error = self._load.residual(frame.background_load)
            attenuation_error = self._attenuation.residual(frame.site_attenuation_db)
            if self._load.variance is not None:
                for uid, site_id, active in associations:
                    if active is not None:
                        sat = self.geometry.full_sat_index[active.sat_id]
                        site = self.geometry.site_index[site_id]
                        deviations[uid] = max(self._load.deviation(load_error, sat),
                                              self._attenuation.deviation(attenuation_error, site))
            if self.calibration is not None:
                self._record(load_error, attenuation_error)
        else:
            self._partial_rows = 0

        self._load.update(frame.background_load, load_error)
        self._attenuation.update(frame.site_attenuation_db, attenuation_error)
        self._frame = frame
        self._decision_index = decision_index
        return ObservationInfo(MappingProxyType(deviations))

    def _sample_states(
        self, calibration: FrozenCalibration, current_load: np.ndarray,
        current_attenuation: np.ndarray, rows: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        gather = self.geometry.sat_gather
        load = np.empty((_SAMPLE_COUNT, rows, len(gather)), dtype=np.float64)
        attenuation = np.empty((_SAMPLE_COUNT, rows, current_attenuation.size), dtype=np.float64)
        load[:, 0] = current_load
        attenuation[:, 0] = current_attenuation
        if rows == 1:
            return load, attenuation

        frozen_count = len(calibration.load_innovations)
        mature = tuple(self._mature)
        pool_size = frozen_count + len(mature)
        block_starts = range(1, rows, self._block_ticks)
        for sample_index in range(_SAMPLE_COUNT):
            rng = np.random.default_rng(np.random.SeedSequence((self.cfg.seed, self._decision_index, sample_index)))
            for start, block_id in zip(block_starts, rng.integers(pool_size, size=len(block_starts))):
                end = min(start + self._block_ticks, rows)
                length = end - start
                if block_id < frozen_count:
                    block_load = calibration.load_innovations[block_id]
                    block_attenuation = calibration.attenuation_innovations[block_id]
                else:
                    block_load, block_attenuation = mature[block_id - frozen_count]
                load[sample_index, start:end] = block_load[:length, gather]
                attenuation[sample_index, start:end] = block_attenuation[:length]
        self._load.recurse(load, gather)
        self._attenuation.recurse(attenuation, slice(None))
        return load, attenuation

    def forecast(self, tick: int, horizon_steps: int, *, sample: bool = False) -> ForecastView:
        """Forecast [tick, tick + H * step_ticks), with exact observed microstep zero."""
        frame = self._frame
        if frame is None or tick != frame.tick:
            raise ValueError('forecast requires a current observation at its start tick')
        if horizon_steps < 1:
            raise ValueError('forecast horizon must be positive')
        calibration = self.calibration
        if sample and calibration is None:
            raise ValueError('risk samples require a frozen calibration bundle')

        rows = horizon_steps * self.step_ticks
        end = tick + rows
        geometry = self.geometry
        if end > len(geometry.times_s):
            raise ValueError('forecast horizon exceeds the public geometry grid')
        window = slice(tick, end)
        gather = geometry.sat_gather
        offsets = np.arange(rows)[:, None]
        current_load = frame.background_load[gather]
        load = self._load.point(current_load, offsets, gather)
        attenuation = self._attenuation.point(frame.site_attenuation_db, offsets, slice(None))
        sat_fault = frame.satellite_fault[gather]
        snr = geometry.clear_snr_db[window]
        elevation = geometry.elevation_deg[window]
        rate = compute_rate_bps(self.cfg.resources, snr, elevation, attenuation, sat_fault)
        rate[0] = frame.rate_bps
        feeder = (np.isfinite(geometry.feeder_delay_ms[window])
                  & ~sat_fault[:, None] & ~frame.gateway_fault)
        capacity = np.where(frame.gateway_fault, 0.0, frame.gateway_capacity_bps)

        sample_load = sample_rate = budget_load = budget_rate = None
        if sample:
            sample_load, sample_attenuation = self._sample_states(calibration, current_load,
                                                                 frame.site_attenuation_db, rows)
            sample_rate = compute_rate_bps(self.cfg.resources, snr, elevation, sample_attenuation, sat_fault)
            sample_rate[:, 0] = frame.rate_bps
            q = self.cfg.planning.risk_quantile
            # Outward order statistics avoid interpolating a positive rate from a zero-rate outage.
            budget_load = np.quantile(sample_load, q, axis=0, method='higher')
            budget_rate = np.quantile(sample_rate, 1 - q, axis=0, method='lower')

        return ForecastView(
            start_tick=tick, horizon_steps=horizon_steps, step_ticks=self.step_ticks, geometry=geometry,
            load=load, rate_bps=rate, feeder_up=feeder, gateway_bps=capacity,
            sample_load=sample_load, sample_rate_bps=sample_rate,
            budget_load=budget_load, budget_rate_bps=budget_rate,
        )
