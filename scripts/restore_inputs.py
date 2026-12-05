"""Restore single-hop references in an extracted submission, without third-party packages."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat


_SHA = re.compile('[a-f0-9]{64}')
_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', re.I)
_INPUTS = ('artifacts/benchmarks/', 'artifacts/runs/', 'artifacts/calibration/', 'data/tle/',
           'src/paph/resources/fixtures/calibration/')


def _member(root, name):
    if (not isinstance(name, str) or not name.startswith(_INPUTS) or
            any(not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', part) or part.endswith('.') or
                _DEVICE.fullmatch(part) for part in name.split('/'))):
        raise ValueError(f'Invalid input reference: {name!r}')
    path = root / name
    if path.resolve() != path or any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)):
        raise ValueError(f'Symlink in input reference: {name}')
    return path


def _regular(path):
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f'Expected a regular file: {path.name}')
    return path


def _hash(path):
    with _regular(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _checks(root):
    result = {}
    with _regular(root / 'SHA256SUMS').open(encoding='utf-8') as stream:
        for line in stream:
            digest, name = line.rstrip('\n').split('  ', 1)
            if not _SHA.fullmatch(digest) or name in result:
                raise ValueError('Invalid or repeated checksum')
            result[name] = digest
    return result


def restore(root: Path) -> None:
    root = root.resolve(strict=True)
    checks = _checks(root)
    mapping = root / 'INPUT_REFERENCES.json'
    if _hash(mapping) != checks.get(mapping.name):
        raise ValueError('Input reference map SHA-256 mismatch')
    with mapping.open(encoding='utf-8') as stream:
        doc = json.load(stream)
    if doc['schema_version'] != 1 or not isinstance(doc['aliases'], list):
        raise ValueError('Unknown input reference schema')
    records = doc['aliases']
    destinations = {r['path'] for r in records}
    if len(destinations) != len(records):
        raise ValueError('Duplicate input destination')
    verified = set()
    pending = []
    # Check the complete plan first. A conflicting destination is never replaced, even on reruns.
    for record in records:
        name, source, digest = (record[k] for k in ('path', 'source', 'sha256'))
        dst, src = _member(root, name), _member(root, source)
        if (source in destinations or not isinstance(digest, str) or not _SHA.fullmatch(digest) or
                checks.get(name) != digest or checks.get(source) != digest):
            raise ValueError('Unbound or chained input reference')
        if src not in verified:
            if _hash(src) != digest:
                raise ValueError(f'Canonical source SHA-256 mismatch: {source}')
            verified.add(src)
        if dst.exists():
            if not src.samefile(_regular(dst)) and _hash(dst) != digest:
                raise ValueError(f'Conflicting existing input: {name}')
        else:
            pending.append((src, dst, digest))
    for src, dst, digest in pending:
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, dst)
        except OSError as exc:
            if exc.errno not in {errno.EXDEV, errno.EACCES, errno.EPERM, errno.ENOTSUP, errno.ENOSYS, errno.EMLINK}:
                raise
            # Exclusive creation matters on filesystems without hardlinks. Remove only our own partial copy.
            with src.open('rb') as reader, dst.open('xb') as writer:
                try:
                    shutil.copyfileobj(reader, writer, length=1024 * 1024)
                    writer.flush()
                    if _hash(dst) != digest:
                        raise ValueError('Restored copy SHA-256 mismatch')
                except BaseException:
                    writer.close()
                    dst.unlink()
                    raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        restore(args.root)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Restoration refused: {exc}\n')
