"""Read sampled states from saved resource intervals; never interpolate a connection."""
from __future__ import annotations

from array import array
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import json
from math import isfinite, prod
from pathlib import Path
from sys import intern
from zipfile import ZipFile

import numpy as np
from numpy.lib import format as npformat

from paph.api.downloads import File, identifier, require
from paph.api.errors import ApiError


def _finite(v):
    x = float(v)
    require(isfinite(x))
    return x


@dataclass(slots=True)
class EventIndex:
    times: array
    offsets: array
    types: list[str]
    ues: list[str | None]

    def rows(self, terminal_id, after, lo, hi, kind=None):
        a = max(after, bisect_left(self.times, lo))
        b = bisect_right(self.times, hi)
        return (i for i in range(a, b) if (terminal_id is None or self.ues[i] == terminal_id)
                and (kind is None or self.types[i] == kind))


@lru_cache(maxsize=12)
def _index(path: Path, sha: str) -> EventIndex:
    # Keep offsets and only the predicate fields, not copies of proposal payloads.
    times, offsets, kinds, ues = array('d'), array('Q'), [], []
    with path.open('rb') as src:
        for line in src:
            e = json.loads(line, parse_constant=_finite, parse_float=_finite)
            t = e['time_s']
            require(e['event_id'] == len(times) + 1 and (not times or t >= times[-1]) and isfinite(t))
            times.append(t)
            offsets.append(src.tell() - len(line))
            kinds.append(intern(identifier(e['type'])))
            ue = e.get('ue_id')
            ues.append(None if ue is None else intern(identifier(ue)))
    return EventIndex(times, offsets, kinds, ues)


def event_page(f: File, terminal_id, after, limit, lo, hi, kind):
    path = f.checked()
    index = _index(path, f.sha)
    rows = index.rows(terminal_id, after, lo, hi, kind)
    items = []
    with path.open('rb') as src:
        for i in rows:
            if len(items) == limit:
                return {'items': items, 'next_after': items[-1]['event_id']}
            src.seek(index.offsets[i])
            items.append(json.loads(src.readline(), parse_constant=_finite, parse_float=_finite))
    return {'items': items, 'next_after': None}


def window(duration, lo, hi):
    lo = 0. if lo is None else lo
    hi = duration if hi is None else hi
    if not (0 <= lo <= hi <= duration):
        raise ApiError(422, 'invalid_time_window', '时间范围超出模拟区间。')
    return lo, hi


def _rows(z, name, first=0, stop=None):
    # NPZ has no block index, so seeking crosses compressed bytes, but a
    # narrow time window need not materialize full trajectory or geometry
    # columns in RAM. The simulator writes numeric C-order .npy members.
    with z.open(name + '.npy') as src:
        version = npformat.read_magic(src)
        require(version in ((1, 0), (2, 0)))
        reader = npformat.read_array_header_1_0 if version == (1, 0) else npformat.read_array_header_2_0
        shape, fortran, dtype = reader(src)
        require(not fortran and dtype.kind in 'biuf' and shape)
        stop = shape[0] if stop is None else stop
        require(0 <= first <= stop <= shape[0])
        size = prod(shape[1:]) * dtype.itemsize
        src.seek(src.tell() + first * size)
        data = src.read((stop - first) * size)
        return np.frombuffer(data, dtype=dtype).reshape(stop - first, *shape[1:]), shape[0]


def _resources(z, prefix, unit, ids, row, first, stop):
    budget, used, reserved = (_rows(z, f'{prefix}_{k}_{unit}', first, max(stop, row + 1))[0]
                              for k in ('budget', 'used', 'reserved'))
    row -= first
    frame = [{'id': label, 'budget_' + unit: float(b), 'used_' + unit: float(u), 'reserved_' + unit: float(r)}
             for label, b, u, r in zip(ids, budget[row], used[row], reserved[row], strict=True)]
    total = used[:stop-first] + reserved[:stop-first]
    avail = budget[:stop-first]
    require(not np.any((avail == 0) & (total != 0)))
    np.divide(total, avail, out=total, where=avail != 0)
    return frame, np.max(total, axis=1, initial=0.)


def project(trace: File, events: File, geometry: File, cfg, axes, policy, ue, lo, hi, cap, at):
    ues, sites = axes['terminal_ids'], axes['site_ids']
    sats, gateways = axes['sat_ids'], axes['gateway_ids']
    uj = slice(None) if ue is None else slice(ues.index(ue), ues.index(ue) + 1)
    duration = cfg.duration_s
    with ZipFile(trace.checked()) as z:
        starts, ends = (_rows(z, key)[0] for key in ('start_s', 'end_s'))
        require(len(starts) and starts[0] == 0 and np.isclose(ends[-1], duration))
        # [start,end): a confirmation at a shared boundary belongs to the new
        # state. At duration there is no further service interval to invent.
        row = min(len(starts) - 1, int(starts.searchsorted(at, side='right')) - 1)
        now, tick = float(starts[row]), int(_rows(z, 'tick', row, row + 1)[0][0])
        first = min(int(ends.searchsorted(lo, side='right')), len(starts) - 1)
        stop = max(first + 1, int(starts.searchsorted(hi, side='left')))
        span = slice(first, stop)
        queues = _rows(z, 'queue_bits', first, max(stop, row + 1))[0][:, uj].sum(axis=2)
        active, ag, pending, pg, confirm = (_rows(z, key, row, row + 1)[0][0] for key in
            ('active_sat', 'active_gateway', 'pending_sat', 'pending_gateway', 'confirm_at_s'))

        def link(s, g):
            if s == -1 and g == -1:
                return None
            require(0 <= s < len(sats) and 0 <= g < len(gateways))
            return {'sat_id': sats[s], 'gateway_id': gateways[g]}

        terminals = [{'id': ues[i], 'site_id': cfg.terminals[i].site_id, 'active': link(active[i], ag[i]),
                      'pending': link(pending[i], pg[i]), 'confirm_at_s': None if confirm[i] == -1 else float(confirm[i]),
                      'queue_bits': float(queues[row-first, j])} for j, i in enumerate(range(*uj.indices(len(ues))))]
        sf, sat_util = _resources(z, 'sat', 's', sats, row, first, stop)
        gf, gw_util = _resources(z, 'gateway', 'bits', gateways, row, first, stop)
        series = {'queue_bits': queues[:stop-first].sum(axis=1),
                  'outage': np.any(_rows(z, 'outage_causes', first, stop)[0][:, uj], axis=1),
                  'goodput_bps': _rows(z, 'delivered_bits', first, stop)[0][:, uj].sum(axis=(1, 2)) / (ends[span] - starts[span]),
                  'sat_util': sat_util, 'gateway_util': gw_util}
    with ZipFile(geometry.checked()) as z:
        elevation, ticks = _rows(z, 'elevation_deg', tick, tick + 1)
        visibility, vis_ticks = _rows(z, 'rem_vis_s', tick, tick + 1)
        elev, vis = elevation[0], visibility[0]
        require(ticks == vis_ticks and elev.shape == vis.shape == (len(sites), len(sats)))
    candidates = []
    selected_site = None if ue is None else terminals[0]['site_id']
    for j, site in enumerate(sites):
        if selected_site is not None and site != selected_site:
            continue
        for s in np.flatnonzero(elev[j] >= cfg.resources.min_elev_deg):
            end = min((ticks - 1) * cfg.dt_sim, tick * cfg.dt_sim + vis[j, s])
            candidates.append({'site_id': site, 'sat_id': sats[s], 'elevation_deg': float(elev[j, s]),
                               'remaining_visible_s': float(max(0., end - now))})
    # Group contiguous original intervals, rather than sampling every nth row:
    # even a 35 ms interruption survives aggregation as an extremum and marker.
    count = min(cap, stop - first)
    cuts = [i * (stop - first) // count for i in range(count + 1)]
    buckets = []
    require(all(np.isfinite(x).all() for x in series.values()))
    for a, b in zip(cuts[:-1], cuts[1:]):
        buckets.append({'start_s': max(lo, float(starts[first+a])), 'end_s': min(hi, float(ends[first+b-1])),
                        **{k: [float(v[a:b].min()), float(v[a:b].max())] for k, v in series.items()}, 'markers': Counter()})
    index = _index(events.checked(), events.sha)
    boundaries = [b['start_s'] for b in buckets]
    for i in index.rows(ue, 0, lo, hi):
        buckets[bisect_right(boundaries, index.times[i]) - 1]['markers'][index.types[i]] += 1
    frame = {'time_s': now, 'terminals': terminals, 'candidates': candidates, 'satellites': sf, 'gateways': gf}
    return {'policy_id': policy, 'terminal_id': ue, 'from_s': lo, 'to_s': hi, 'buckets': buckets, 'frame': frame}
