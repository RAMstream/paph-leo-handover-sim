from __future__ import annotations

import errno
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

from paph.api.store import ResultStore
from paph.benchmark.cases import execute_case
from paph.config import scenario_config
from paph.io import file_hash, read_json, write_json
from paph.materials.archive import _Entry, _result, _write_archive
from paph.simulation.artifacts import verify


_SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/restore_inputs.py'
restore = runpy.run_path(str(_SCRIPT))['restore']


def test_relocated_archived_inputs_restore_and_replay(tmp_path):
    inputs = tmp_path / 'inputs'
    result = inputs / 'runs' / 'tiny'
    cfg = scenario_config('tiny', overrides={'duration_s': 2, 'dt_plan': 1})
    run = execute_case(cfg, ['strongest_signal'], result)
    # Independent strategy publications sharing the same seed and external world.
    other = inputs / 'runs' / 'second'
    second_doc = execute_case(cfg, ['max_visible'], other)
    (result / 'private-original.pdf').write_text('not a manifest member')
    (inputs / 'jobs.sqlite3').write_text('not a result')
    stage = tmp_path / 'publication'
    stage.mkdir()
    store = ResultStore(inputs)
    entries = [_Entry('scripts/restore_inputs.py', _SCRIPT), *_result(store, 'run', result, run),
               *_result(store, 'run', other, second_doc)]
    archive = _write_archive(stage, entries)
    assert (stage / 'submission.zip.sha256').read_text() == f'{file_hash(archive)}  submission.zip\n'
    relocated = tmp_path / 'independent' / 'new directory'
    with ZipFile(archive) as z:
        names = set(z.namelist())
        assert 'artifacts/runs/tiny/exogenous.npz' in names and 'artifacts/runs/second/exogenous.npz' not in names
        assert not any(n.endswith(('.sqlite3', '.pdf')) for n in names)
        z.extractall(relocated)
    shutil.rmtree(inputs)
    subprocess.run([sys.executable, '-I', relocated / 'scripts/restore_inputs.py'], cwd=tmp_path, check=True)
    root = relocated / 'artifacts/runs'
    assert verify(root / 'second')['verified'] and verify(root / 'tiny')['policy_count'] == 1
    subprocess.run(['sha256sum', '--quiet', '-c', 'SHA256SUMS'], cwd=relocated, check=True)
    restore(relocated)  # already restored; safe on either hardlink or copy filesystems
    with pytest.raises(FileExistsError):
        _write_archive(stage, entries)


def test_claiming_known_digest_does_not_bypass_duplicate_verification(tmp_path):
    source = tmp_path / 'original'
    source.write_bytes(b'canonical')
    altered = tmp_path / 'other'
    altered.write_bytes(b'tampered')
    digest = file_hash(source)
    with pytest.raises(ValueError, match='SHA-256'):
        _write_archive(tmp_path, [_Entry('artifacts/runs/A/exogenous.npz', source, digest, True),
                                  _Entry('artifacts/runs/B/exogenous.npz', altered, digest, True)])
    assert not (tmp_path / 'submission.zip').exists()
    assert not (tmp_path / 'submission.zip.sha256').exists()


def _references(root, source='data/tle/raw/catalog/raw.tle', dest='artifacts/runs/one/dataset/raw.tle'):
    root.mkdir()
    original = root / 'data/tle/raw/catalog/raw.tle'
    original.parent.mkdir(parents=True)
    original.write_bytes(b'frozen sample\n')
    digest = file_hash(original)
    mapping = root / 'INPUT_REFERENCES.json'
    write_json(mapping, {'schema_version': 1, 'aliases': [{'source': source, 'path': dest, 'sha256': digest}]})
    (root / 'SHA256SUMS').write_text(f'{file_hash(mapping)}  INPUT_REFERENCES.json\n{digest}  {source}\n{digest}  {dest}\n')
    return original, root / dest


@pytest.mark.parametrize('field', ['source', 'dest'])
@pytest.mark.parametrize('name', ['artifacts/runs/../../outside', '/tmp/external-named-input',
                                  'data/tle/raw/../unbound', 'data/tle/C:\\input', 'scripts/restore_inputs.py'])
def test_refuses_hostile_references_even_if_checksums_repeat_them(tmp_path, field, name):
    root = tmp_path / 'extracted'
    _references(root, **{field: name})
    with pytest.raises(ValueError, match='Invalid input reference'):
        restore(root)


@pytest.mark.parametrize('side', ['source', 'destination'])
def test_no_symlinked_input_directory_on_either_side(tmp_path, side):
    root = tmp_path / 'extracted'
    src, dst = _references(root)
    outside = tmp_path / 'outside'
    if side == 'source':
        src.parent.rename(outside)
        src.parent.symlink_to(outside, target_is_directory=True)
    else:
        dst.parent.parent.mkdir(parents=True)
        outside.mkdir()
        dst.parent.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='Symlink'):
        restore(root)
    if side == 'destination':
        assert not (outside / dst.name).exists()


def test_canonical_tamper_and_existing_conflict_do_not_replace_anything(tmp_path):
    root = tmp_path / 'extracted'
    src, dst = _references(root)
    src.write_bytes(b'some other orbit')
    with pytest.raises(ValueError, match='source SHA-256'):
        restore(root)
    assert not dst.exists()
    src.write_bytes(b'frozen sample\n')
    dst.parent.mkdir(parents=True)
    dst.write_bytes(b'do not overwrite')
    with pytest.raises(ValueError, match='Conflicting'):
        restore(root)
    assert dst.read_bytes() == b'do not overwrite'


def test_copy_when_hardlinks_unavailable_and_tampered_map_refused(tmp_path, monkeypatch):
    root = tmp_path / 'extracted'
    src, dst = _references(root)

    def denied(*_):
        raise OSError(errno.EXDEV, 'cross-device link')

    monkeypatch.setattr(os, 'link', denied)
    restore(root)
    assert not src.samefile(dst) and file_hash(dst) == file_hash(src)
    mapping = root / 'INPUT_REFERENCES.json'
    write_json(mapping, {**read_json(mapping), 'aliases': []})
    with pytest.raises(ValueError, match='map SHA-256'):
        restore(root)
