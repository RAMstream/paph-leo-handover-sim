"""Immutable research validation receipts, separate from the published calibration."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from paph.io import canonical, fingerprint, read_json


def _sync(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdir(path: Path) -> None:
    if not path.parent.is_dir():
        _mkdir(path.parent)
    path.mkdir(exist_ok=True)
    if path.is_symlink():
        raise ValueError(f'Symlink in checkpoint directory: {path}')
    _sync(path.parent)


def _install(path: Path, value: dict) -> bool:
    # A killed writer may leave a dotfile. Only the final name is ever consulted.
    with NamedTemporaryFile(dir=path.parent, prefix='.pending-', delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            tmp.write(canonical(value) + b'\n')
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(pending, path)  # atomic creation, never replace even a corrupt receipt
            except FileExistsError:
                return False
            return True
        finally:
            pending.unlink()
            _sync(path.parent)


def _read(path: Path):
    if path.is_symlink():
        raise ValueError(f'Symlink checkpoint: {path}')
    try:
        return read_json(path)
    except ValueError as exc:
        raise ValueError(f'Invalid checkpoint JSON: {path}') from exc


@dataclass(frozen=True)
class ValidationReceipts:
    trials: Path
    context_hash: str
    predictor_hash: str

    @classmethod
    def open(cls, root: Path, context: dict) -> ValidationReceipts:
        digest = fingerprint(context)
        folder = root / digest
        _mkdir(root)
        _mkdir(folder)
        record = folder / 'context.json'
        if not _install(record, context) and fingerprint(_read(record)) != digest:
            raise ValueError(f'Checkpoint context hash mismatch: {record}')
        _mkdir(folder / 'trials')
        return cls(folder / 'trials', digest, context['provisional']['predictor.json'])

    def load(self, identity: dict) -> dict | None:
        path = self.trials / (fingerprint(identity) + '.json')
        try:
            document = _read(path)
        except FileNotFoundError:
            return None
        if isinstance(document, dict) and set(document) == {'identity', 'row', 'sha256'}:
            row = document['row']
            header = identity['trial']
            if (fingerprint(document['identity']) == path.stem and isinstance(row, dict)
                    and row.keys() == header.keys() | {'summary'} and isinstance(row['summary'], dict)
                    and all(type(row['summary'].get(k)) in (int, float) for k in ('critical_loss', 'p10_satisfaction'))
                    and all(row[k] == v for k, v in header.items())
                    and document['sha256'] == fingerprint([identity, row])):
                # The link could have appeared just before a concurrent writer's directory fsync.
                _sync(path.parent)
                return row
        raise ValueError(f'Invalid or mismatched validation checkpoint: {path}')

    def commit(self, identity: dict, row: dict) -> dict:
        path = self.trials / (fingerprint(identity) + '.json')
        if _install(path, {'identity': identity, 'row': row, 'sha256': fingerprint([identity, row])}):
            return row
        # Another writer won. Use only its verified record, not an uncommitted result.
        existing = self.load(identity)
        if existing is None:
            raise ValueError(f'Committed validation checkpoint disappeared: {path}')
        return existing
