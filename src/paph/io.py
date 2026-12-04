"""Canonical JSON, local file integrity and single-owner directory publication."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import file_digest, sha256
import json
from math import isfinite
from pathlib import Path
import shutil
import tempfile
from typing import Iterator


def canonical(data: object) -> bytes:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def fingerprint(data: object) -> str:
    return sha256(canonical(data)).hexdigest()


def file_hash(path: Path) -> str:
    with path.open("rb") as src:
        return file_digest(src, "sha256").hexdigest()


def write_json(path: Path, data: object) -> None:
    path.write_bytes(canonical(data) + b"\n")


def read_json(path: Path):
    def reject(value: str):
        raise ValueError(f"Non-finite JSON number: {value}")

    def parse_float(value: str) -> float:
        number = float(value)
        if not isfinite(number):
            reject(value)
        return number

    return json.loads(path.read_bytes(), parse_constant=reject, parse_float=parse_float)


def member(root: Path, rel: str) -> Path:
    """Only regular members inside a published tree; never follow an escaping symlink."""
    if not rel or "\\" in rel or Path(rel).is_absolute() or any(p in ("", ".", "..") for p in rel.split("/")):
        raise ValueError("Invalid manifest member")
    path = (root / rel).resolve(strict=True)
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("Invalid manifest member")
    return path


@contextmanager
def publication(destination: Path) -> Iterator[Path]:
    """Writers prepare siblings on one filesystem. Never replace a published tree."""
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(destination)
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    try:
        yield staging
        if not any(staging.iterdir()):
            raise ValueError("Empty publication")
        # A concurrently published, nonempty directory cannot be replaced by rename(2).
        if destination.exists():
            raise FileExistsError(destination)
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
