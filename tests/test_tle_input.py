from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import socket

import pytest

from paph.config import load_config
from paph.environment import tle
from paph.io import read_json, write_json


_FIXTURE = Path(__file__).resolve().parents[1] / 'data/fixtures/tle/skyfield.tle'


def _checksum(line: bytes) -> bytes:
    n = sum(int(chr(c)) if 48 <= c <= 57 else c == 45 for c in line[:-1]) % 10
    return line[:-1] + str(n).encode()


def _download(monkeypatch, payload):
    def open_url(url, *, timeout):
        assert url == 'https://celestrak.org/NORAD/elements/gp.php?GROUP=starlink&FORMAT=tle'
        return BytesIO(payload)
    monkeypatch.setattr(tle, 'urlopen', open_url)


def test_acquisition_preserves_exact_bytes_and_separate_provenance(tmp_path, monkeypatch):
    data = _FIXTURE.read_bytes().replace(b'\n', b'\r\n')
    _download(monkeypatch, data)
    raw = tle.fetch_tle(tmp_path)
    first = (raw.parent / 'manifest.json').read_bytes()
    again = tle.fetch_tle(tmp_path)
    assert raw != again and raw.read_bytes() == again.read_bytes() == data
    assert (raw.parent / 'manifest.json').read_bytes() == first
    manifest = read_json(raw.parent / 'manifest.json')
    assert manifest['retrieved_utc'].endswith('Z')
    assert manifest['epochs_utc']['35812'] == '2020-01-08T09:18:30.389472Z'
    assert manifest['sha256'] == sha256(data).hexdigest()
    path = tle.freeze_tle(raw, tmp_path / 'frozen', load_config(overrides={'dt_sim': 5.0}))
    assert read_json(path)['provenance']['retrieved_utc'] == manifest['retrieved_utc']


@pytest.mark.parametrize('problem', ['empty', 'html', 'invalid_name', 'checksum', 'mismatch', 'duplicate',
                                     'truncated', 'extra', 'epoch', 'elements'])
def test_rejects_entire_invalid_catalogue_without_publishing(tmp_path, monkeypatch, problem):
    name, l1, l2, *_ = _FIXTURE.read_bytes().splitlines()
    good = b'\n'.join((name, l1, l2)) + b'\n'
    broken = {
        'empty': b'', 'html': b'<!doctype html>\n<html>error</html>', 'invalid_name': b'<html>\n' + l1 + b'\n' + l2,
        'checksum': good[:-2] + str((int(good[-2:-1])+1) % 10).encode() + b'\n',
        'mismatch': b'\n'.join((l1, _checksum(l2.replace(b'28868', b'28869', 1)))),
        'duplicate': good * 2, 'truncated': good + name + b'\n' + l1, 'extra': good + b'extra footer',
        'epoch': b'\n'.join((_checksum(l1.replace(b'20011.', b'19366.')), l2)),
        'elements': b'\n'.join((l1, _checksum(l2.replace(b'0.0175', b'0x0175')))),
    }
    _download(monkeypatch, broken[problem])
    with pytest.raises(ValueError):
        tle.fetch_tle(tmp_path)
    assert not list(tmp_path.iterdir())


def _both_sites_config():
    sites = [s.model_dump() for s in load_config().sites]
    sites[-1].update(lat_deg=40.0, lon_deg=-107.0)  # Also see ANIK, below the Beijing horizon.
    return load_config(overrides={'sites': sites, 'dt_sim': 5.0})


@pytest.fixture(scope='module')
def frozen(tmp_path_factory):
    root = tmp_path_factory.mktemp('published')
    return tle.freeze_tle(_FIXTURE, root, _both_sites_config())


def test_real_fixture_freezes_numeric_union_and_replays_without_network(tmp_path, frozen, monkeypatch):
    def no_internet(*args, **kwargs):
        pytest.fail('Network access during local freeze or verify')
    monkeypatch.setattr(socket.socket, 'connect', no_internet)
    source = tmp_path / 'renamed-input'
    shutil.copyfile(_FIXTURE, source)
    path = tle.freeze_tle(source, tmp_path / 'result', _both_sites_config())
    assert path.parent.name == frozen.parent.name
    # A relocated raw file has no known acquisition metadata; never infer its source from its contents.
    assert read_json(path)['provenance']['source_url'] is None
    meta, records = tle.load_dataset(frozen, path.parent.name)
    assert meta['provenance']['source_url'].startswith('https://github.com/skyfielders/')
    assert meta['t0_utc'] == '2020-01-09T13:49:00Z'  # Median of four raw epochs, before applying 7-day limit.
    assert meta['eligible_count'] == 3 and len(meta['epochs_utc']) == 4
    assert meta['sat_ids'] == ['28868', '35812']  # Unsighted low-inclination Swift and stale ISS are excluded.
    assert [rec[0] for rec in records] == ['ANIK F-1R', 'PALAPA D']
    assert meta['valid_windows_s'] == [[-1200.0, 690.5], [5400.0, 6090.5]]
    assert meta['artifacts']['raw']['sha256'] != meta['artifacts']['selected']['sha256']
    beijing = tle.freeze_tle(source, tmp_path / 'result', load_config(overrides={'dt_sim': 5.0}))
    assert beijing.parent.name != path.parent.name and read_json(beijing)['sat_ids'] == ['35812']


@pytest.mark.parametrize('change', ['id', 'site', 'epoch', 'axis', 'raw_hash', 'subset_hash',
                                    'missing_raw', 'missing_subset', 'forged_subset', 'raw_substitution'])
def test_verify_rejects_tamper_or_loss(frozen, tmp_path, change):
    root = tmp_path / 'relocated'
    shutil.copytree(frozen.parent, root)
    path = root / 'manifest.json'
    m = read_json(path)
    expected = m['dataset_id']
    raw, selected = (root / m['artifacts'][k]['path'] for k in ('raw', 'selected'))
    if change == 'id':
        expected = '0' * 16
    elif change == 'site':
        m['sites'][0]['lat_deg'] += 1
    elif change == 'epoch':
        m['t0_utc'] = '2020-01-09T13:50:00Z'
    elif change == 'axis':
        m['sat_ids'].reverse()
    elif change == 'raw_hash':
        raw.write_bytes(raw.read_bytes().replace(b'\n', b'\r\n'))
    elif change == 'subset_hash':
        selected.write_bytes(selected.read_bytes() + b'\n')
    elif change == 'missing_raw':
        raw.unlink()
    elif change == 'missing_subset':
        selected.unlink()
    elif change == 'forged_subset':
        contents = selected.read_bytes().replace(b'PALAPA D', b'OTHER')
        selected.write_bytes(contents)
        m['artifacts']['selected']['sha256'] = sha256(contents).hexdigest()
    else:
        shutil.copyfile(selected, raw)
        m['artifacts']['raw']['sha256'] = sha256(raw.read_bytes()).hexdigest()
    write_json(path, m)
    with pytest.raises((FileNotFoundError, ValueError)):
        tle.load_dataset(path, expected)


def test_missing_unusable_and_misidentified_inputs_are_not_replaced(tmp_path):
    cfg = load_config(overrides={'dt_sim': 5.0, 'resources': {'min_elev_deg': 90.0}})
    absent = tmp_path / 'missing.tle'
    with pytest.raises(FileNotFoundError):
        tle.freeze_tle(absent, tmp_path / 'output', cfg)
    with pytest.raises(ValueError, match='No eligible'):
        tle.freeze_tle(_FIXTURE, tmp_path / 'output', cfg)
    shutil.copyfile(_FIXTURE, absent)
    write_json(tmp_path / 'missing.tle.provenance.json', {
        'source_url': 'https://example.org/', 'retrieved_utc': None, 'sha256': '0'*64})
    with pytest.raises(ValueError, match='provenance hash'):
        tle.freeze_tle(absent, tmp_path / 'output', cfg)
    assert not (tmp_path / 'output').exists()
