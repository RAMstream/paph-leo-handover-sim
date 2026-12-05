"""Offline SGP4 propagation and WGS84 ground looks on a fixed time grid."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from functools import cache

import numpy as np

from paph.config import SiteConfig


@cache
def _timescale():
    from skyfield.api import load

    return load.timescale(builtin=True)


class Propagator:
    """Share Skyfield's times (and their cached Earth orientation) across satellites."""

    def __init__(self, t0_iso: str, offsets_s: np.ndarray, sites: Sequence[SiteConfig],
                 gateways: Sequence[SiteConfig]):
        from skyfield.api import wgs84

        origin = _timescale().from_datetime(datetime.fromisoformat(t0_iso))
        self._times = origin + np.asarray(offsets_s, dtype=np.float64) / 86400.0
        self._n_sites = len(sites)
        observers = (*sites, *gateways)
        latitude = np.array([o.lat_deg for o in observers])
        longitude = np.array([o.lon_deg for o in observers])
        self._observer_km = wgs84.latlon(latitude, longitude).itrs_xyz.km.T
        # The local zenith is normal to the WGS84 ellipsoid, not geocentric radial.
        phi, lam = np.radians(latitude), np.radians(longitude)
        self._up = np.column_stack((np.cos(phi) * np.cos(lam), np.cos(phi) * np.sin(lam), np.sin(phi)))

    def looks(self, name: str, line1: str, line2: str) -> tuple[np.ndarray, ...]:
        """Return site/gateway elevations (deg), slant ranges (km), and the SGP4 failure mask."""
        from skyfield.api import EarthSatellite
        from skyfield.framelib import itrs

        state = EarthSatellite(line1, line2, name, _timescale()).at(self._times)
        xyz = state.frame_xyz(itrs).km.T
        errors = np.fromiter((m is not None for m in state.message), dtype=bool, count=len(xyz))
        errors |= ~np.isfinite(xyz).all(axis=1)
        # Some SGP4 errors (notably decay) still return finite coordinates.
        # Neither those nor nonfinite coordinates represent an allocatable link.
        elevation = np.empty((len(xyz), len(self._observer_km)))
        distance = np.empty_like(elevation)
        with np.errstate(invalid='ignore', divide='ignore'):
            for i, (observer, up) in enumerate(zip(self._observer_km, self._up, strict=True)):
                los = xyz - observer
                np.sqrt(np.einsum('ij,ij->i', los, los), out=distance[:, i])
                sin_alt = np.einsum('ij,j->i', los, up) / distance[:, i]
                elevation[:, i] = np.degrees(np.arcsin(np.clip(sin_alt, -1.0, 1.0)))
        elevation[errors] = -90.0
        distance[errors] = np.inf
        n = self._n_sites
        return elevation[:, :n], distance[:, :n], elevation[:, n:], distance[:, n:], errors
