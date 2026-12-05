"""Fit and freeze identity-aligned AR priors and joint one-step innovations."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from zipfile import BadZipFile

import numpy as np

from paph.config import ExperimentConfig, SelectorConfig
from paph.environment.orbit import OrbitGeometry

PREDICTOR_VERSION = 1
BLOCK_PLAN_STEPS = 4
Config = ExperimentConfig | SelectorConfig


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _file_hash(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@dataclass(frozen=True, slots=True)
class CalibrationKey:
    dataset_id: str
    orbit_fingerprint: str
    sites: tuple[tuple[str, float, float], ...]
    sat_ids: tuple[str, ...]
    dt_sim: float
    dt_plan: float

    @classmethod
    def from_geometry(cls, geometry: OrbitGeometry, cfg: Config) -> CalibrationKey:
        sites = tuple((site.id, site.lat_deg, site.lon_deg) for site in cfg.sites)
        if tuple(site[0] for site in sites) != geometry.site_ids or geometry.dt_sim != cfg.dt_sim:
            raise ValueError('calibration site axis or microstep grid disagrees with geometry')
        return cls(cfg.orbit_dataset_id, geometry.orbit_fingerprint, sites,
                   geometry.full_sat_ids, cfg.dt_sim, cfg.dt_plan)

    @property
    def block_ticks(self) -> int:
        return BLOCK_PLAN_STEPS * round(self.dt_plan / self.dt_sim)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(_json_bytes({'version': PREDICTOR_VERSION, **asdict(self)})).hexdigest()

    def require_match(self, expected: CalibrationKey) -> None:
        if self.sat_ids != expected.sat_ids:
            raise ValueError('calibration satellite ID axis mismatch')
        if self.sites != expected.sites:
            raise ValueError('calibration site ID or coordinates mismatch')
        if self != expected:
            raise ValueError('calibration dataset/orbit or time-grid fingerprint mismatch')


@dataclass(frozen=True, slots=True, eq=False)
class CalibrationTrace:
    """One contiguous observed interval; distinct traces never share a transition."""

    sat_ids: tuple[str, ...]
    site_ids: tuple[str, ...]
    load: np.ndarray          # [microstep, full satellite ID]
    attenuation_db: np.ndarray  # [microstep, site ID]

    def validate(self, key: CalibrationKey) -> None:
        if self.sat_ids != key.sat_ids:
            raise ValueError('observed calibration satellite ID axis mismatch')
        if self.site_ids != tuple(site[0] for site in key.sites):
            raise ValueError('observed calibration site ID axis mismatch')
        for data, width, name, ceiling in (
            (self.load, len(self.sat_ids), 'load', 1.0),
            (self.attenuation_db, len(self.site_ids), 'attenuation', np.inf),
        ):
            if data.shape != (len(self.load), width):
                raise ValueError(f'observed calibration {name} shape does not match the ID/time axes')
            if not np.isfinite(data).all() or data.min(initial=0) < 0 or data.max(initial=0) > ceiling:
                raise ValueError(f'observed calibration {name} is outside its physical range')


@dataclass(frozen=True, slots=True, eq=False)
class ARPrior:
    """Per-identity AR(1) parameters at one physical microstep."""

    mean: np.ndarray
    phi: np.ndarray
    innovation_scale: np.ndarray

    def phi_at(self, elapsed_s: float, dt_sim: float) -> np.ndarray:
        return np.power(self.phi, elapsed_s / dt_sim)

    def payload(self) -> dict[str, list[float]]:
        return {'mean': self.mean.tolist(), 'phi': self.phi.tolist(),
                'innovation_scale': self.innovation_scale.tolist()}

    def __post_init__(self) -> None:
        for name in ('mean', 'phi', 'innovation_scale'):
            array = np.asarray(getattr(self, name), dtype=np.float64)
            if array.ndim != 1 or not np.isfinite(array).all() or np.any(array < 0):
                raise ValueError(f'invalid AR {name} vector')
            # Small vectors use immutable backing, even if constructed from an external view.
            object.__setattr__(self, name, np.frombuffer(array.tobytes(), dtype=array.dtype))
        if self.mean.shape != self.phi.shape or self.mean.shape != self.innovation_scale.shape:
            raise ValueError('AR parameter widths differ')
        if np.any(self.phi > 1):
            raise ValueError('AR persistence must lie in [0, 1]')


@dataclass(frozen=True, slots=True, eq=False)
class CalibrationPriors:
    key: CalibrationKey
    load: ARPrior
    attenuation: ARPrior

    def __post_init__(self) -> None:
        if (self.load.mean.size != len(self.key.sat_ids) or np.any(self.load.mean > 1)
                or self.attenuation.mean.size != len(self.key.sites)):
            raise ValueError('calibration prior parameters do not match their physical ID axes')


@dataclass(frozen=True, slots=True, eq=False)
class FrozenCalibration:
    priors: CalibrationPriors
    load_innovations: np.ndarray         # [block, microstep, full satellite ID]
    attenuation_innovations: np.ndarray  # [block, microstep, site ID]

    @property
    def key(self) -> CalibrationKey:
        return self.priors.key

    def __post_init__(self) -> None:
        n = len(self.load_innovations)
        for data, width in ((self.load_innovations, len(self.key.sat_ids)),
                            (self.attenuation_innovations, len(self.key.sites))):
            if not n or data.shape != (n, self.key.block_ticks, width) or data.dtype.kind != 'f':
                raise ValueError('calibration innovation library has an invalid block or ID axis')
            if not all(np.isfinite(block).all() for block in data):
                raise ValueError('calibration innovation library contains non-finite values')
            # Fit/load own these buffers; do not duplicate a potentially large library.
            data.flags.writeable = False


def _trace_batch(traces: Iterable[CalibrationTrace], key: CalibrationKey) -> tuple[CalibrationTrace, ...]:
    batch = tuple(traces)
    if not batch:
        raise ValueError('calibration requires observed traces')
    for trace in batch:
        trace.validate(key)
    return batch


def _fit_ar(values: tuple[np.ndarray, ...]) -> ARPrior:
    total = sum(len(trace) for trace in values)
    transitions = sum(max(0, len(trace) - 1) for trace in values)
    if not transitions:
        raise ValueError('calibration requires at least one observed transition')
    mean = sum(trace.sum(axis=0, dtype=np.float64) for trace in values) / total
    n = len(mean)
    lag2 = np.zeros(n)
    covariance = np.zeros(n)
    next2 = np.zeros(n)
    for trace in values:
        delta = trace - mean
        lag, nxt = delta[:-1], delta[1:]
        lag2 += np.einsum('ti,ti->i', lag, lag)
        covariance += np.einsum('ti,ti->i', lag, nxt)
        next2 += np.einsum('ti,ti->i', nxt, nxt)
    # Restrict the physical-time mean-reversion model to nonnegative persistence.
    phi = np.divide(covariance, lag2, out=np.zeros(n), where=lag2 > 0)
    np.clip(phi, 0.0, 1.0, out=phi)
    scale = np.sqrt(np.maximum(0.0, next2 - 2 * phi * covariance + phi**2 * lag2) / transitions)
    return ARPrior(mean, phi, scale)


def _fit_priors(key: CalibrationKey, traces: tuple[CalibrationTrace, ...]) -> CalibrationPriors:
    return CalibrationPriors(key, _fit_ar(tuple(t.load for t in traces)),
                             _fit_ar(tuple(t.attenuation_db for t in traces)))


def fit_priors(geometry: OrbitGeometry, cfg: Config, traces: Iterable[CalibrationTrace]) -> CalibrationPriors:
    """Fit on observed training prefixes only; reuse the result on separate block runs."""
    key = CalibrationKey.from_geometry(geometry, cfg)
    return _fit_priors(key, _trace_batch(traces, key))


def _write_residuals(out: np.ndarray, trace: np.ndarray, prior: ARPrior) -> None:
    rows = out.shape[0] * out.shape[1]
    # Use float64 for subtracting the fitted point prediction; store compact float32 blocks.
    out.reshape(rows, trace.shape[1])[:] = trace[1:rows + 1] - (
        prior.mean + prior.phi * (trace[:rows] - prior.mean)
    )


def fit_calibration(
    geometry: OrbitGeometry, cfg: Config, traces: Iterable[CalibrationTrace], *,
    priors: CalibrationPriors | None = None,
) -> FrozenCalibration:
    """Build complete, nonoverlapping joint blocks; never bridge independent traces.

    With explicit priors only the block library is fitted, leaving the prior fit frozen.
    """
    key = CalibrationKey.from_geometry(geometry, cfg)
    batch = _trace_batch(traces, key)
    if priors is None:
        priors = _fit_priors(key, batch)
    else:
        priors.key.require_match(key)
    ticks = key.block_ticks
    counts = [max(0, len(trace.load) - 1) // ticks for trace in batch]
    count = sum(counts)
    if not count:
        raise ValueError('calibration requires at least one complete four-planning-step innovation block')
    load = np.empty((count, ticks, len(key.sat_ids)), dtype=np.float32)
    attenuation = np.empty((count, ticks, len(key.sites)), dtype=np.float32)
    offset = 0
    for trace, size in zip(batch, counts):
        if not size:
            continue
        end = offset + size
        _write_residuals(load[offset:end], trace.load, priors.load)
        _write_residuals(attenuation[offset:end], trace.attenuation_db, priors.attenuation)
        offset = end
    return FrozenCalibration(priors, load, attenuation)


def save_calibration(calibration: FrozenCalibration, output: Path) -> dict[str, str]:
    """Write the two calibration payloads and return their SHA-256s for a run manifest."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    path = output / 'blocks.npz'
    np.savez(path, load=calibration.load_innovations, attenuation_db=calibration.attenuation_innovations)
    blocks_hash = _file_hash(path)
    payload = {
        'version': PREDICTOR_VERSION, 'key': asdict(calibration.key),
        'fingerprint': calibration.key.fingerprint, 'blocks_sha256': blocks_hash,
        'load': calibration.priors.load.payload(), 'attenuation_db': calibration.priors.attenuation.payload(),
    }
    encoded = _json_bytes({'predictor': payload, 'sha256': hashlib.sha256(_json_bytes(payload)).hexdigest()}) + b'\n'
    (output / 'predictor.json').write_bytes(encoded)
    return {'predictor.json': hashlib.sha256(encoded).hexdigest(), 'blocks.npz': blocks_hash}


def load_calibration(
    source: Path, geometry: OrbitGeometry, cfg: Config, *, expected_hash: str | None = None,
) -> FrozenCalibration:
    """Load verified payloads; expected_hash optionally anchors predictor.json to a manifest."""
    source = Path(source)
    expected = CalibrationKey.from_geometry(geometry, cfg)
    try:
        encoded = (source / 'predictor.json').read_bytes()
        if expected_hash is not None and hashlib.sha256(encoded).hexdigest() != expected_hash:
            raise ValueError('predictor.json manifest SHA-256 mismatch')
        document = json.loads(encoded)
        payload = document['predictor']
        if hashlib.sha256(_json_bytes(payload)).hexdigest() != document['sha256']:
            raise ValueError('predictor.json payload SHA-256 mismatch')
        if payload['version'] != PREDICTOR_VERSION:
            raise ValueError('unsupported calibration predictor version')
        key_data = payload['key']
        key = CalibrationKey(
            key_data['dataset_id'], key_data['orbit_fingerprint'],
            tuple(tuple(site) for site in key_data['sites']), tuple(key_data['sat_ids']),
            key_data['dt_sim'], key_data['dt_plan'],
        )
        if key.fingerprint != payload['fingerprint']:
            raise ValueError('calibration identity fingerprint mismatch')
        key.require_match(expected)
        priors = CalibrationPriors(key, ARPrior(**payload['load']), ARPrior(**payload['attenuation_db']))
        blocks_path = source / 'blocks.npz'
        with blocks_path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != payload['blocks_sha256']:
                raise ValueError('blocks.npz SHA-256 mismatch')
            stream.seek(0)
            with np.load(stream, allow_pickle=False) as blocks:
                if set(blocks.files) != {'load', 'attenuation_db'}:
                    raise ValueError('unexpected calibration innovation fields')
                return FrozenCalibration(priors, blocks['load'], blocks['attenuation_db'])
    except (OSError, KeyError, TypeError, ValueError, EOFError, BadZipFile) as exc:
        raise ValueError(f'invalid calibration bundle: {exc}') from exc
