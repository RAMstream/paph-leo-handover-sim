"""Simplified, interference-free access channel shared by truth and forecasts."""

from __future__ import annotations

import math

import numpy as np

from paph.config import ResourceConfig

_EFFICIENCY_LIMIT = 6.0  # bit/s/Hz
_EFFICIENCY_LIMIT_DB = 10.0 * math.log10(2.0**_EFFICIENCY_LIMIT - 1.0)


def clear_sky_snr_db(elevation_deg: np.ndarray, range_km: np.ndarray) -> np.ndarray:
    """Relative free-space loss around 700 km plus a simple atmospheric term."""
    sin_elevation = np.sin(np.radians(np.clip(elevation_deg, 1.0, 90.0)))
    fspl_delta = 20.0 * np.log10(np.maximum(range_km, 500.0) / 700.0)
    snr = 15.5 - fspl_delta - (1.6 / sin_elevation - 1.6)
    return np.where(elevation_deg > 0.0, snr, -20.0)


def compute_rate_bps(
    resources: ResourceConfig,
    clear_snr_db: np.ndarray,
    elevation_deg: np.ndarray,
    site_attenuation_db: np.ndarray,
    satellite_fault: np.ndarray,
) -> np.ndarray:
    """Return full-airtime access rates, before gateway or shared resource limits.

    Geometry ends in [site, sat]; zenith attenuation ends in [site], and the
    satellite fault mask in [sat] on the same satellite axis as geometry.
    Leading dimensions (e.g. sample and/or microstep) follow NumPy broadcasting.
    """
    slant = np.sin(np.radians(np.clip(elevation_deg, 10.0, 90.0)))
    snr_db = clear_snr_db - np.atleast_1d(site_attenuation_db)[..., :, None] / slant
    usable = (
        (elevation_deg >= resources.min_elev_deg)
        & (snr_db >= resources.snr_threshold_db)
        & ~np.atleast_1d(satellite_fault)[..., None, :]
    )
    np.minimum(snr_db, _EFFICIENCY_LIMIT_DB, out=snr_db)
    np.divide(snr_db, 10.0, out=snr_db)
    np.power(10.0, snr_db, out=snr_db)
    np.log1p(snr_db, out=snr_db)
    return np.where(usable, (resources.bandwidth_hz / math.log(2.0)) * snr_db, 0.0)
