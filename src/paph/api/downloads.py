"""Immutable manifest members and relocatable, whitelist-only ZIP exports."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from zipfile import ZIP_STORED, ZipFile

from paph.io import file_hash, member


_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*\Z')
_SHA = re.compile(r'[0-9a-f]{64}\Z')


def require(ok):
    if not ok:
        raise ValueError('Invalid result manifest or record')


def identifier(value: str) -> str:
    require(isinstance(value, str) and _ID.fullmatch(value))
    return value


def artifact_key(value: str) -> str:
    for part in value.split(':'):
        identifier(part)
    return value


def signature(path: Path) -> tuple[int, ...]:
    st = path.stat()
    # On Windows ctime is the creation time, even after an in-place rewrite.
    return st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size


@lru_cache(maxsize=8192)
def _hash(path: Path, stamp: tuple[int, ...]) -> str:
    return file_hash(path)


@dataclass(frozen=True, slots=True)
class File:
    root: Path
    rel: str
    sha: str

    def path(self) -> Path:
        # Disallow links even within a tree: equality also checks every parent,
        # including the store's runs/benchmarks roots after index refresh.
        path = member(self.root, self.rel)
        require(path == self.root / self.rel)
        return path

    def checked(self) -> Path:
        path = self.path()
        require(_hash(path, signature(path)) == self.sha)
        return path


def manifest_file(root: Path) -> File:
    path = member(root, 'manifest.json')
    require(path == root / 'manifest.json')
    return File(root, 'manifest.json', _hash(path, signature(path)))


def members(root: Path, entries: dict) -> dict[str, File]:
    files = {}
    seen = {'manifest.json'}
    for key, entry in entries.items():
        rel, digest = entry['path'], entry['sha256']
        require(artifact_key(key) not in {'bundle', 'manifest'} and _SHA.fullmatch(digest))
        require(rel not in seen and all(_ID.fullmatch(part) for part in rel.split('/')))
        seen.add(rel)
        f = File(root, rel, digest)
        f.path()
        files[key] = f
    return files


def bundle(entries: Iterable[tuple[str, File]]) -> Path:
    # Hash the actual bytes written, not a second open before adding the member.
    # NPZ/figures are already compressed. ZIP64 supports large research exports.
    seen = set()
    with NamedTemporaryFile(prefix='paph-export-', suffix='.zip', delete=False) as tmp:
        dest = Path(tmp.name)
    try:
        with ZipFile(dest, 'w', compression=ZIP_STORED) as archive:
            for name, f in entries:
                require(name not in seen)
                seen.add(name)
                digest = sha256()
                with f.path().open('rb') as source, archive.open(name, 'w', force_zip64=True) as target:
                    while chunk := source.read(1 << 20):
                        digest.update(chunk)
                        target.write(chunk)
                require(digest.hexdigest() == f.sha)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest
