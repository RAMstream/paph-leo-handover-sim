"""A committed case is an immutable run plus its input-bound receipt, renamed together."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from paph.benchmark.checkpoints import _install, _sync
from paph.io import file_hash, fingerprint, member, read_json, write_json


@contextmanager
def _lease(path, *, shared=False):
    import fcntl
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        op = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(fd, op | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _plain(root, rel):
    path = member(root, rel)
    if path != root / rel:
        raise ValueError(f'Symlink in checkpoint: {rel}')
    return path


def _link(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dest)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copyfile(src, dest)


@dataclass(frozen=True)
class CaseCheckpoints:
    records: Path
    scratch: Path
    context_hash: str

    @classmethod
    @contextmanager
    def open(cls, root: Path, context: dict):
        root.mkdir(parents=True, exist_ok=True)
        with _lease(root):
            digest = fingerprint(context)
            binding = root / 'context.json'
            if binding.is_symlink():
                raise ValueError('Symlink in checkpoint context')
            if not binding.exists():
                if any(not p.name.startswith('.pending-') for p in root.iterdir()):
                    raise ValueError('Nonempty checkpoint directory without its input context')
                _install(binding, context)
            if fingerprint(read_json(binding)) != digest:
                raise ValueError('Benchmark checkpoint context differs from current inputs or runtime')
            records = root / 'cases'
            if records.is_symlink():
                raise ValueError('Symlink in checkpoint case registry')
            records.mkdir(exist_ok=True)
            # A dead coordinator can leave large, uncommitted worlds. Reclaim only
            # its private scratch, and never while an orphan worker is still using it.
            for stale in root.glob('.attempt-*'):
                with _lease(stale):
                    shutil.rmtree(stale)
            with TemporaryDirectory(prefix='.attempt-', dir=root) as tmp:
                yield cls(records, Path(tmp), digest)

    def worker_lease(self):
        return _lease(self.scratch, shared=True)

    def retained(self, cid):
        path = self.records / cid
        if path.is_symlink():
            raise ValueError(f'Symlink in checkpoint case: {cid}')
        return path if path.exists() else None

    def _receipt(self, cid, digest):
        return {'case_id': cid, 'manifest_sha256': digest,
                'binding_sha256': fingerprint([self.context_hash, cid, digest])}

    def publish_case(self, cid, source, destination, expected, config_hash, dataset_hash, *, fresh):
        from paph.simulation.artifacts import _POLICY_FILES
        # Only registered members are linked; never follow a retained directory
        # symlink or copy stray/unfinished data into a published benchmark.
        root = source / 'run'
        if root.is_symlink():
            raise ValueError(f'Symlink in checkpoint run: {cid}')
        manifest = _plain(root, 'manifest.json')
        digest = file_hash(manifest)
        receipt = self._receipt(cid, digest)
        if not fresh and read_json(_plain(source, 'receipt.json')) != receipt:
            raise ValueError(f'Invalid benchmark case receipt: {cid}')
        record = read_json(manifest)
        if any(record.get(key) != val for key, val in expected.items()):
            raise ValueError(f'Case does not match benchmark inputs: {cid}')
        paths = {'config': 'config.json', 'exogenous': 'exogenous.npz'}
        overrides = {}
        if 'policy_configs' in record:
            paths['policy_configs'] = 'policy_configs.json'
            overrides = read_json(_plain(root, paths['policy_configs']))
        config = read_json(_plain(root, paths['config']))
        if (any(record[k] != rel for k, rel in paths.items()) or
                fingerprint([config, overrides]) != config_hash):
            raise ValueError(f'Case does not match resolved configuration: {cid}')
        entries = record['artifacts']
        if dataset_hash is not None:
            entry = entries['dataset_manifest']
            if entry != {'path': config['constellation']['dataset_path'], 'sha256': dataset_hash}:
                raise ValueError(f'Frozen dataset mismatch: {cid}')
            paths['dataset_manifest'] = entry['path']
            dataset = read_json(_plain(root, entry['path']))
            for key, data in dataset['artifacts'].items():
                key = 'dataset:' + key
                paths[key] = 'dataset/' + data['path']
                if entries[key]['sha256'] != data['sha256']:
                    raise ValueError(f'Frozen dataset artifact mismatch: {cid}')
        if set(record['policies']) != set(expected['policy_ids']):
            raise ValueError(f'Incomplete policy registry: {cid}')
        for policy, result in record['policies'].items():
            if result['status'] != 'succeeded':
                raise ValueError(f'Incomplete policy result: {cid}/{policy}')
            for key, filename in _POLICY_FILES.items():
                rel = f'policies/{policy}/{filename}'
                if result[key] != rel:
                    raise ValueError(f'Invalid policy artifact path: {cid}/{policy}')
                paths[key + ':' + policy] = rel
        if set(entries) != set(paths):
            raise ValueError(f'Invalid case artifact registry: {cid}')
        for key, rel in paths.items():
            src = _plain(root, rel)
            if entries[key] != {'path': rel, 'sha256': file_hash(src)}:
                raise ValueError(f'Checkpoint artifact SHA-256 mismatch: {cid}/{key}')
        if fresh:
            write_json(source / 'receipt.json', receipt)
            target = self.records / cid
            source.rename(target)
            _sync(self.records)
            root = target / 'run'
        for rel in (*paths.values(), 'manifest.json'):
            _link(root / rel, destination / rel)
        return digest
