"""Extract a trusted PAPH submission into a fresh directory, restore inputs, replay and redraw.

The adjacent checksum detects corruption; supply a previously recorded --sha256 to bind
this audit to a specific delivery. Does not install dependencies or invoke a network client.
"""
from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile


_HASH = re.compile(r'[a-f0-9]{64}')


def _digest(path):
    with path.open('rb') as f:
        return file_digest(f, 'sha256').hexdigest()


def _name(text):
    path = PurePosixPath(text)
    if (not text or path.is_absolute() or str(path) != text or '..' in path.parts or '.' == text
            or PureWindowsPath(text).drive or '\\' in text or any(ord(c) < 32 for c in text)):
        raise ValueError('Invalid relative archive member')
    return text


def _checksums(text):
    hashes = {}
    for line in text.splitlines():
        digest, sep, name = line.partition('  ')
        if not sep or not _HASH.fullmatch(digest) or name in hashes:
            raise ValueError('Invalid SHA256SUMS line or duplicate name')
        hashes[_name(name)] = digest
    if not hashes or 'SHA256SUMS' in hashes:
        raise ValueError('Invalid SHA256SUMS membership')
    return hashes


def _extract(archive, root):
    """Before running any packaged code, verify every byte in the ZIP and every alias declaration."""
    with ZipFile(archive) as z:
        members = {}
        for entry in z.infolist():
            name = _name(entry.orig_filename)
            if name in members or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG):
                raise ValueError('Duplicate or nonregular ZIP member')
            members[name] = entry
        hashes = _checksums(z.read(members['SHA256SUMS']).decode('utf-8'))
        if missing := members.keys() - hashes.keys() - {'SHA256SUMS'}:
            raise ValueError(f'Unlisted ZIP member: {min(missing)}')
        for name, entry in members.items():
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            digest = sha256()
            with z.open(entry) as src, path.open('xb') as dest:
                while chunk := src.read(1024 * 1024):
                    digest.update(chunk)
                    dest.write(chunk)
            if name != 'SHA256SUMS' and digest.hexdigest() != hashes[name]:
                raise ValueError(f'Corrupt ZIP member: {name}')
        refs = json.loads((root / 'INPUT_REFERENCES.json').read_text(encoding='utf-8'))
        aliases = set()
        if refs['schema_version'] != 1:
            raise ValueError('Unknown input alias format')
        for row in refs['aliases']:
            name, src = _name(row['path']), _name(row['source'])
            if (name in aliases or name in members or src not in members or
                    not hashes.get(name) or hashes[name] != hashes.get(src) or hashes[name] != row['sha256']):
                raise ValueError('Invalid input alias or source hash')
            aliases.add(name)
        if hashes.keys() - members.keys() != aliases:
            raise ValueError('Omitted member is not a declared input alias')
    return hashes, aliases


def _bound_studies(benchmarks):
    from paph.io import member, read_json
    from paph.simulation.artifacts import provenance

    runtime = provenance()
    hashes = {key: runtime[key] for key in ('code_hash', 'dependency_hash')}
    ids = {}
    for profile in ('paper', 'ablation', 'scaling', 'tle'):
        manifest = read_json(member(benchmarks, f'{profile}/manifest.json'))
        if (manifest.get('schema_version'), manifest.get('kind'), manifest.get('status'), manifest.get('profile')) != (
                2, 'benchmark', 'succeeded', profile):
            raise ValueError(f'Not a completed {profile} study')
        for key, actual in hashes.items():
            if manifest.get(key) != actual:
                raise ValueError(f'{profile} {key} differs from the extracted numerical source or installed dependencies')
        ids[profile] = manifest['benchmark_id']
        if profile == 'paper':
            paper = manifest
    return paper, {**hashes, 'benchmark_ids': ids}


def _numerical_audit(out):
    import contextlib
    import io
    from uuid import UUID

    root = Path.cwd()
    def offline(event, args):
        if event in ('socket.getaddrinfo', 'socket.connect', 'socket.sendto'):
            raise RuntimeError('External network access is disabled during the audit')
    sys.addaudithook(offline)
    sys.path.insert(0, str(root / 'src'))
    import paph
    import paph.benchmark.plots
    import paph.cli
    import paph.simulation.artifacts
    from paph.io import file_hash, member, read_json
    modules = (paph, paph.cli, paph.benchmark.plots, paph.simulation.artifacts)
    if not all(Path(m.__file__).resolve().is_relative_to(root / 'src') for m in modules):
        raise ValueError('Simulation code did not come from the extracted package')
    studies = root / 'artifacts/benchmarks'
    m, provenance = _bound_studies(studies)
    rehearsal = read_json(member(root, 'artifacts/ui/rehearsal.json'))
    run_id = str(UUID(rehearsal['run_id']))
    case = root / 'artifacts' / 'runs' / run_id
    if read_json(member(case, 'manifest.json'))['run_id'] != run_id:
        raise ValueError('Wrong demonstration case')
    with contextlib.redirect_stdout(io.StringIO()) as buf:
        if paph.cli.main(['replay', str(case), '--verify']):
            raise ValueError('Recorded replay failed')
    receipt = json.loads(buf.getvalue())
    if receipt != rehearsal['verified'] or not receipt['verified'] or receipt['policy_count'] != 3:
        raise ValueError('Replay differs from the technical rehearsal')
    bench = studies / 'paper'
    if m['benchmark_id'] != rehearsal['paper_id']:
        raise ValueError('Figure is not from the registered completed paper experiment')
    records = m['summary_artifacts']
    summary = read_json(member(bench, records['summary']['path']))
    if not any(r['scope'] == 'overall' and r['n'] == r['expected_n'] == 10 for r in summary['statistics']):
        raise ValueError('Missing ten-block paper comparison')
    paph.benchmark.plots.plot_paired(summary, out)
    digest = file_hash(out)
    if digest != records['paired_figure']['sha256'] or digest != file_hash(member(bench, records['paired_figure']['path'])):
        raise ValueError('Redraw differs; check the pinned plotting stack, fonts and renderer')
    return dict(run_id=run_id, verified=receipt, benchmark_id=m['benchmark_id'], paired_figure_sha256=digest, provenance=provenance,
                network_check='Python socket audit hook; no install', code_root='src/paph')


def audit(archive, trusted_digest, scratch=None):
    archive = archive.resolve(strict=True)
    if not _HASH.fullmatch(trusted_digest) or _digest(archive) != trusted_digest:
        raise ValueError('Submission archive SHA-256 mismatch')
    with TemporaryDirectory(prefix='paph-offline-', dir=scratch or archive.parent) as temp:
        space = Path(temp)
        root = space / 'extracted'
        root.mkdir()
        hashes, aliases = _extract(archive, root)
        env = dict(os.environ, UV_OFFLINE='1', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1',
                   MPLCONFIGDIR=str(space / 'matplotlib'))
        subprocess.run([sys.executable, '-IB', 'scripts/restore_inputs.py', '--root', str(root)], cwd=root, env=env,
                       check=True, stdout=subprocess.DEVNULL)
        for name in aliases:
            path = root / name
            if path.resolve(strict=True) != path or _digest(path) != hashes[name]:
                raise ValueError(f'Restored input differs: {name}')
        command = ("import json,runpy,sys; from pathlib import Path; "
                   "print(json.dumps(runpy.run_path('scripts/verify_offline.py')['_numerical_audit'](Path(sys.argv[1]))))")
        result = subprocess.run([sys.executable, '-IB', '-c', command, space / 'paired.png'],
                                cwd=root, env=env, check=True, stdout=subprocess.PIPE, text=True)
        return {**json.loads(result.stdout), 'schema_version': 1, 'archive_sha256': trusted_digest,
                'expanded_members_hashed': len(hashes), 'input_alias_count': len(aliases)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--sha256', help='trusted outer digest (default: adjacent .sha256)')
    parser.add_argument('--scratch', type=Path, help='filesystem with space for an independent extraction')
    parser.add_argument('--receipt', type=Path, help='write a new JSON audit receipt; never overwrite')
    args = parser.parse_args()
    try:
        digest = args.sha256
        if digest is None:
            sidecar = Path(str(args.archive) + '.sha256')
            digest = _checksums(sidecar.read_text(encoding='utf-8'))[args.archive.name]
        if args.receipt and args.receipt.exists():
            raise FileExistsError(args.receipt)
        result = json.dumps(audit(args.archive, digest, args.scratch), ensure_ascii=False, sort_keys=True, indent=2)
        if args.receipt:
            with args.receipt.open('x', encoding='utf-8') as receipt:
                receipt.write(result + '\n')
        print(result)
    except (BadZipFile, KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f'Offline verification failed: {exc}\n')


if __name__ == '__main__':
    main()
