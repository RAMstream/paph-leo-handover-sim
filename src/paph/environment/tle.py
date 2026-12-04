"""Acquire once; select and verify offline. A dataset path is always the manifest file.

``artifacts.raw`` is the unmodified input, ``artifacts.selected`` canonical named
triplets in numeric NORAD order. ``valid_windows_s`` are inclusive offsets from
``t0_utc``. The axis ``sat_ids`` contains decimal strings, including for Alpha-5
catalogue numbers. Acquisition metadata does not affect the dataset identity.
"""
from __future__ import annotations

from calendar import isleap
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
import re
from urllib.request import urlopen

import numpy as np

from paph.config import ExperimentConfig, load_config
from paph.io import fingerprint, member, publication, read_json, write_json


_SOURCE = 'https://celestrak.org/NORAD/elements/gp.php?GROUP=starlink&FORMAT=tle'
_WINDOWS = ((-1200.0, 690.5), (5400.0, 6090.5))  # 600 s + 18 × 5 s + 0.5 s
_AGE = timedelta(days=7)
_ALPHA5 = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
_CAT = r'(?:[ 0-9]{5}|[A-HJ-NP-Z][0-9]{4})'
_LINE1 = re.compile(rf'1 {_CAT}[UCS] (?: {{8}}|[0-9]{{5}}[ A-Z0-9]{{3}}) [0-9]{{5}}\.[0-9]{{8}} '
                    r'[ +\-]\.[0-9]{8} [ +\-][0-9]{5}[+\-][0-9] '
                    r'[ +\-][0-9]{5}[+\-][0-9] [0-9] [ 0-9]{4}[0-9]')
_LINE2 = re.compile(rf'2 {_CAT} [ 0-9]{{3}}\.[0-9]{{4}} [ 0-9]{{3}}\.[0-9]{{4}} [0-9]{{7}} '
                    r'[ 0-9]{3}\.[0-9]{4} [ 0-9]{3}\.[0-9]{4} [ 0-9]{2}\.[0-9]{8}[ 0-9]{5}[0-9]')
_RULE = 'any site at or above min_elev_deg, either window, excluding SGP4 errors'
_ID_FIELDS = ('t0_utc', 'sat_ids', 'sites', 'selection_rule', 'max_epoch_age_days', 'min_elev_deg',
              'valid_windows_s', 'dt_sim_s')


@dataclass(frozen=True, slots=True)
class _Record:
    sat_id: str
    epoch: datetime
    lines: tuple[str, str, str]


def _utc(value: datetime) -> str:
    return value.isoformat().replace('+00:00', 'Z')


def _catalog(field: str) -> str:
    if field[0].isalpha():
        return str((10 + _ALPHA5.index(field[0])) * 10000 + int(field[1:]))
    number = int(field)
    if number <= 0:
        raise ValueError('Invalid NORAD ID')
    return str(number)


def _epoch(line: str) -> datetime:
    yy = int(line[18:20])
    year = (1900 if yy >= 57 else 2000) + yy
    day = int(line[20:23])
    if not 1 <= day <= 365 + isleap(year):
        raise ValueError('Invalid TLE epoch day')
    # One unit in the eight-place fraction of a UTC day is exactly 864 µs.
    return datetime(year, 1, 1, tzinfo=UTC) + timedelta(days=day-1, microseconds=int(line[24:32])*864)


def _validate_line(line: str, pattern: re.Pattern[str]) -> None:
    if not pattern.fullmatch(line):
        raise ValueError('Invalid TLE element line format')
    checksum = sum(int(c) if c.isdigit() else c == '-' for c in line[:-1]) % 10
    if checksum != int(line[-1]):
        raise ValueError('Invalid TLE checksum')


def _parse(data: bytes) -> dict[str, _Record]:
    # Keep element columns intact. Never skip a malformed record or return a partial catalogue.
    lines = [line.removesuffix('\r') for line in data.decode('ascii').split('\n') if line.strip()]
    records: dict[str, _Record] = {}
    i = 0
    while i < len(lines):
        name = None
        if not lines[i].startswith('1 '):
            name = lines[i].strip().removeprefix('0 ').strip()
            if not name or not name.isprintable() or '<' in name or '>' in name or name.startswith('2 '):
                raise ValueError('Invalid TLE object name')
            i += 1
        if i + 2 > len(lines):
            raise ValueError('Truncated TLE record')
        l1, l2 = lines[i:i+2]
        i += 2
        _validate_line(l1, _LINE1)
        _validate_line(l2, _LINE2)
        sat_id = _catalog(l1[2:7])
        if l1[2:7] != l2[2:7] or sat_id in records:
            raise ValueError(f'Mismatched or duplicate NORAD ID: {sat_id}')
        if not (l1[64:68].strip().isdigit() and l2[63:68].strip().isdigit()
                and 0 <= float(l2[8:16]) <= 180 and float(l2[52:63]) > 0
                and all(0 <= float(l2[k:k+8]) < 360 for k in (17, 34, 43))):
            raise ValueError(f'Invalid TLE orbital fields: {sat_id}')
        records[sat_id] = _Record(sat_id, _epoch(l1), (name or sat_id, l1, l2))
    if not records:
        raise ValueError('Empty TLE catalogue')
    return records


def _epochs(records: dict[str, _Record]) -> dict[str, str]:
    return {key: _utc(record.epoch) for key, record in records.items()}


def _reference_time(records: dict[str, _Record]) -> datetime:
    epochs = sorted(record.epoch for record in records.values())
    lo, hi = epochs[(len(epochs)-1)//2], epochs[len(epochs)//2]
    return (lo + (hi-lo)/2).replace(second=0, microsecond=0)


def _selected_bytes(records: dict[str, _Record], ids: list[str]) -> bytes:
    return ''.join(line + '\n' for key in ids for line in records[key].lines).encode('ascii')


def fetch_tle(output: Path) -> Path:
    """Publish validated CelesTrak bytes beside a timestamped acquisition manifest."""
    with urlopen(_SOURCE, timeout=60) as response:
        data = response.read()
    now = datetime.now(UTC)
    records = _parse(data)
    digest = sha256(data).hexdigest()
    dest = Path(output) / 'raw' / f'{now:%Y%m%dT%H%M%S%fZ}-{digest[:16]}'
    with publication(dest) as stage:
        (stage / 'raw.tle').write_bytes(data)
        write_json(stage / 'manifest.json', {
            'kind': 'tle_raw', 'schema_version': 1, 'source_url': _SOURCE,
            'retrieved_utc': _utc(now), 'sha256': digest, 'epochs_utc': _epochs(records),
            'artifacts': {'raw': {'path': 'raw.tle', 'sha256': digest}},
        })
    return dest / 'raw.tle'


def _provenance(path: Path, digest: str) -> dict:
    sidecar = path.with_name(path.name + '.provenance.json')
    if sidecar.is_file():
        meta = read_json(sidecar)
    else:
        sibling = path.with_name('manifest.json')
        meta = read_json(sibling) if sibling.is_file() else {}
        if meta.get('kind') != 'tle_raw' or meta['artifacts']['raw']['path'] != path.name:
            return {'source': 'local_file', 'source_url': None, 'retrieved_utc': None, 'sha256': digest}
    if meta.get('sha256') != digest:
        raise ValueError('TLE acquisition provenance hash mismatch')
    date = meta['retrieved_utc']
    if date is not None:
        stamp = datetime.fromisoformat(date)
        if stamp.utcoffset() != timedelta(0):
            raise ValueError('TLE acquisition time must be UTC')
        date = _utc(stamp)
    info = {key: meta[key] for key in ('license', 'description') if key in meta}
    if 'license_file' in meta:
        info['license_text'] = member(path.parent, meta['license_file']).read_text(encoding='utf-8')
    return {'source': 'published_file', 'source_url': meta['source_url'], 'retrieved_utc': date,
            'sha256': digest, **info}


def _identity(manifest: dict) -> str:
    return fingerprint({'raw_sha256': manifest['artifacts']['raw']['sha256'],
                        **{key: manifest[key] for key in _ID_FIELDS}})[:16]


def freeze_tle(input: Path, output: Path, cfg: ExperimentConfig | None = None) -> Path:
    """Freeze one shared visible NORAD axis without allocating a time × catalogue matrix."""
    from paph.environment.tle_geometry import Propagator

    cfg = load_config() if cfg is None else cfg
    path = Path(input)
    data = path.read_bytes()
    raw_hash = sha256(data).hexdigest()
    provenance = _provenance(path, raw_hash)
    records = _parse(data)
    t0 = _reference_time(records)
    offsets = np.concatenate([np.append(np.arange(start, end, cfg.dt_sim), end) for start, end in _WINDOWS])
    geometry = Propagator(_utc(t0), offsets, cfg.sites, ())
    selected = []
    errors = {}
    eligible = 0
    for key in sorted(records, key=int):
        record = records[key]
        if abs(record.epoch-t0) > _AGE:
            continue
        eligible += 1
        elevation, _, _, _, invalid = geometry.looks(*record.lines)
        if (n := int(np.count_nonzero(invalid))):
            errors[key] = n
        if np.any((~invalid) & np.any(elevation >= cfg.resources.min_elev_deg, axis=1)):
            selected.append(key)
    if not selected:
        raise ValueError('No eligible TLE satellites visible on the freeze grid')
    subset = _selected_bytes(records, selected)
    manifest = {
        'kind': 'tle_dataset', 'schema_version': 1, 't0_utc': _utc(t0), 'sat_ids': selected,
        'sites': [site.model_dump(mode='json') for site in cfg.sites],
        'valid_windows_s': [list(w) for w in _WINDOWS], 'dt_sim_s': cfg.dt_sim,
        'selection_rule': _RULE, 'min_elev_deg': cfg.resources.min_elev_deg,
        'max_epoch_age_days': _AGE.days, 'epochs_utc': _epochs(records), 'eligible_count': eligible,
        'propagation': {'skyfield_version': version('skyfield'), 'sgp4_version': version('sgp4'),
                        'timescale': 'builtin', 'samples_per_eligible_satellite': len(offsets),
                        'sgp4_error_samples': sum(errors.values()), 'errors_by_norad': errors},
        'provenance': provenance, 'frozen_utc': _utc(datetime.now(UTC)),
        'artifacts': {'raw': {'path': 'raw.tle', 'sha256': raw_hash},
                      'selected': {'path': 'selected.tle', 'sha256': sha256(subset).hexdigest()}},
    }
    manifest['dataset_id'] = dataset_id = _identity(manifest)
    dest = Path(output) / dataset_id
    if dest.exists():
        load_dataset(dest / 'manifest.json', dataset_id)
    else:
        with publication(dest) as stage:
            (stage / 'raw.tle').write_bytes(data)
            (stage / 'selected.tle').write_bytes(subset)
            write_json(stage / 'manifest.json', manifest)
    return dest / 'manifest.json'


def load_dataset(path: Path, expected_id: str) -> tuple[dict, list[tuple[str, str, str]]]:
    """Verify exact raw/subset bytes, identity and epoch/axis semantics; never propagate here."""
    path = Path(path)
    m = read_json(path)
    if (not isinstance(m, dict) or m.get('kind') != 'tle_dataset' or m.get('schema_version') != 1
            or not set(_ID_FIELDS).issubset(m) or not isinstance(m.get('artifacts'), dict)
            or set(m['artifacts']) != {'raw', 'selected'}
            or any(not isinstance(a, dict) or not isinstance(a.get('path'), str) or not a.get('sha256')
                   for a in m['artifacts'].values())
            or _identity(m) != expected_id or m.get('dataset_id') != expected_id):
        raise ValueError('Frozen TLE dataset identity mismatch')
    payloads = {}
    for key, entry in m['artifacts'].items():
        payload = member(path.parent, entry['path']).read_bytes()
        if sha256(payload).hexdigest() != entry['sha256']:
            raise ValueError(f'Frozen TLE hash mismatch: {key}')
        payloads[key] = payload
    records = _parse(payloads['raw'])
    t0 = _reference_time(records)
    ids = m['sat_ids']
    if (_utc(t0) != m['t0_utc'] or m.get('epochs_utc') != _epochs(records) or m['max_epoch_age_days'] != _AGE.days
            or m['valid_windows_s'] != [list(w) for w in _WINDOWS] or m['selection_rule'] != _RULE
            or not isinstance(m.get('provenance'), dict) or m['provenance'].get('sha256') != m['artifacts']['raw']['sha256']):
        raise ValueError('Invalid frozen TLE epoch, filter or provenance')
    if (not ids or ids != sorted(set(ids), key=int)
            or any(key not in records or abs(records[key].epoch-t0) > _AGE for key in ids)
            or payloads['selected'] != _selected_bytes(records, ids)):
        raise ValueError('Frozen TLE selection does not match raw catalogue and NORAD axis')
    return m, [records[key].lines for key in ids]
