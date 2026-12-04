"""Portable course delivery, assembled from registered publications rather than a working-tree snapshot."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from paph.api.downloads import identifier
from paph.api.store import ResultStore
from paph.io import file_hash, member, read_json
from paph.materials.build import SKILL_REVISION


_PROFILES = ('paper', 'ablation', 'scaling', 'tle', 'smoke')
_SHA = re.compile(r'[0-9a-f]{64}')
_ROOT = ('README.md', 'AGENTS.md', 'LICENSE', 'pyproject.toml', 'uv.lock', 'package.json', 'package-lock.json',
         '.python-version', '.node-version', '.gitignore')
_OUTPUT = ('report.md', 'report.docx', 'report.pdf', 'paph-defense.pptx', 'paph-defense.pdf', 'talk.md',
           'demo.md', 'defense-evidence.json', 'slides-and-notes.md', 'render.json')


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _safe(name):
    if name not in _ROOT:
        for part in name.split('/'):
            _check(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', part), f'Invalid archive path: {name!r}')
    return name


def _file(root, name):
    path = member(root, _safe(name))
    _check(path == root / name, f'Symlink not allowed in source: {name}')
    return path


@dataclass(frozen=True)
class _Entry:
    name: str
    path: Path
    digest: str | None = None
    shared: bool = False


def _entry(root, name, prefix='', digest=None, *, shared=False):
    return _Entry(prefix + name, _file(root, name), digest, shared)


def _listed(root, prefix, manifest_hash=None):
    entry = _entry(root, 'manifest.json', prefix, manifest_hash, shared=True)
    yield entry
    for ref in read_json(entry.path)['artifacts'].values():
        yield _entry(root, ref['path'], prefix, ref['sha256'], shared=True)


def _hashlist(path):
    for line in path.read_text(encoding='utf-8').splitlines():
        digest, name = line.split('  ', 1)
        yield _safe(name.removeprefix('./')), digest


def _sources(project):
    for name in (*_ROOT, 'frontend/index.html', 'frontend/package.json', 'frontend/tsconfig.json',
                 'frontend/playwright.config.ts', 'frontend/vite.config.ts', 'presentation/package.json',
                 'frontend/public/visuals/satellite.svg', 'frontend/public/licenses/NOTICE.txt',
                 'frontend/public/licenses/Carbon-Apache-2.0.txt', 'frontend/public/licenses/Plex-OFL-1.1.txt',
                 'frontend/public/licenses/shadcn-MIT.txt',
                 'scripts/restore_inputs.py', 'scripts/verify_offline.py', 'scripts/cloud_job/run.sh',
                 'scripts/cloud_job/observe.py', 'scripts/cloud_job/status.py', 'scripts/cloud_job/deliver.sh',
                 'scripts/cloud_job/start.py', 'scripts/cloud_job/stages.py',
                 'data/fixtures/prepare_calibration.py',
                 'data/fixtures/tle/LICENSE', 'data/fixtures/tle/skyfield.tle.provenance.json',
                 'data/legacy/SHA256SUMS', 'data/legacy/README.md'):
        yield _entry(project, name)
    # Recursive patterns are limited to source-only roots, never the repository, a workspace's
    # dependencies, arbitrary scripts in a user's working directory, or a producer's staging tree.
    for folder, patterns in (
            ('src/paph', ('*.py', '*/*.py', 'resources/configs/*.yaml', 'resources/configs/*/*.yaml')),
            ('tests', ('test_*.py', 'conftest.py')),
            ('frontend/src', ('**/*.ts', '**/*.tsx', '**/*.css', '**/*.scss')),
            ('frontend/e2e', ('*.ts', '*.mjs')),
            ('presentation', ('*.mjs', '*.py', 'story.md', 'demo-guide.md'))):
        for pattern in patterns:
            for p in sorted((project / folder).glob(pattern)):
                name = p.relative_to(project).as_posix()
                if not any(s.startswith('.') or s == '__pycache__' for s in name.split('/')):
                    yield _entry(project, name)
    fixture = 'src/paph/resources/fixtures/calibration/'
    yield from _listed(project / fixture, fixture)
    tle = 'data/fixtures/tle/skyfield.tle'
    yield _entry(project, tle, digest=read_json(_file(project, tle + '.provenance.json'))['sha256'])
    for name, digest in _hashlist(_file(project, 'data/legacy/SHA256SUMS')):
        yield _entry(project, 'data/legacy/' + name, digest=digest)


def _references(project, skill):
    refs = read_json(_file(project, 'references/manifest.json'))
    tool = refs['pptx_skill']
    prefix = f'tools/anthropic-skills/{SKILL_REVISION}/skills/pptx/'
    _check(tool['commit'] == SKILL_REVISION and tool['offline_path'] + '/' == prefix, 'Wrong slide tool revision')
    for name in ('references/manifest.json', 'references/RIGHTS.txt', 'references/papers.bib',
                 'references/design-sources.md', 'references/report-edition.md', 'references/licenses/SciencePlots-MIT.txt',
                 'references/licenses/OpenMCT-Apache-2.0.txt', 'references/licenses/OpenMCT-NOTICE.txt'):
        yield _entry(project, name)
    for paper in refs['papers']:
        if paper['redistributable'] is True and paper['status'] == 'available':
            _check(paper['id'] == 'mcs' and paper['path'] == f"references/{paper['arxiv_id']}.pdf",
                   'Unexpected redistribution request')
            yield _entry(project, paper['path'], digest=paper['sha256'])
            _check(paper['license_file'] == 'references/licenses/CC-BY-4.0.txt', 'Missing redistribution license')
            yield _entry(project, paper['license_file'])
    for path_key, sha_key in [('upstream_repository_notices', 'upstream_repository_notices_sha256'),
                              ('file_hashes', 'file_hashes_sha256')]:
        name = tool[path_key]
        _check(name.startswith('references/') and not name.endswith('.pdf'), 'Invalid skill metadata path')
        yield _entry(project, name, digest=tool[sha_key])
    checks = list(_hashlist(_file(project, 'references/pptx-skill.sha256')))
    _check(len(checks) == tool['file_count'] and dict(checks).get('LICENSE.txt') == tool['license_sha256'],
           'Incomplete slide tool inventory')
    for name, digest in checks:
        yield _entry(skill, name, prefix, digest)


def _dataset(project, evidence):
    binding = evidence['tle']
    dataset = identifier(binding['dataset_id'])
    prefix = f'data/tle/{dataset}/'
    root = project / prefix
    doc = read_json(_file(root, 'manifest.json'))
    _check(doc['kind'] == 'tle_dataset' and doc['dataset_id'] == dataset and
           all(doc['artifacts'][k]['sha256'] == binding[k + '_sha256'] for k in ('raw', 'selected')),
           'Frozen dataset does not match study')
    yield from _listed(root, prefix, evidence['profiles']['tle']['manifest']['dataset_manifest_hash'])
    provenance = doc['provenance']
    stamp = datetime.fromisoformat(provenance['retrieved_utc']).strftime('%Y%m%dT%H%M%S%fZ')
    rel = f"data/tle/raw/{stamp}-{binding['raw_sha256'][:16]}/"
    raw = read_json(_file(project / rel, 'manifest.json'))
    _check(raw['kind'] == 'tle_raw' and raw['artifacts'] == {'raw': doc['artifacts']['raw']} and
           all(raw[k] == provenance[k] for k in ('sha256', 'source_url', 'retrieved_utc')),
           'Acquisition receipt does not match frozen TLE')
    yield from _listed(project / rel, rel)


def _result(store, kind, directory, doc):
    _check(doc['kind'] == kind and doc['status'] == 'succeeded', 'Incomplete publication: ' + directory.name)
    prefix = f'artifacts/{kind}s/{identifier(directory.name)}/'
    for name, f in store.archive_files(kind, doc[kind + '_id']):
        path = f.path()
        _check(path == directory / name, 'Result ID belongs to another publication')
        yield _Entry(prefix + name, path, f.sha, True)
    if kind == 'benchmark':
        for entry in doc['summary_artifacts'].values():
            name = entry['path']
            friendly = Path(name).name
            if friendly != name:
                # Publisher's symlinks aren't portable; restore a regular file at each friendly name.
                yield _Entry(prefix + friendly, _file(directory, name), entry['sha256'], True)


def _published(benchmarks, ui_dir, evidence):
    root = benchmarks.parent
    store = ResultStore(root)
    profiles = {}
    for profile in _PROFILES:
        directory = benchmarks / profile
        path = _file(directory, 'manifest.json')
        doc = read_json(path)
        _check(doc['profile'] == profile, 'Wrong benchmark profile')
        if profile != 'smoke':
            _check(file_hash(path) == evidence['profiles'][profile]['manifest_sha256'], 'Stale benchmark evidence')
        profiles[profile] = doc
        yield from _result(store, 'benchmark', directory, doc)
    ui = read_json(_file(ui_dir, 'manifest.json'))
    _check(ui == evidence['ui'], 'Stale UI evidence')
    yield _entry(ui_dir, 'manifest.json', 'artifacts/ui/')
    yield _entry(ui_dir, 'rehearsal.json', 'artifacts/ui/')
    rehearsal = read_json(_file(ui_dir, 'rehearsal.json'))
    _check(ui['benchmark_id'] in {d['benchmark_id'] for d in profiles.values()}, 'Missing displayed benchmark')
    ids = {identifier(ui['run_id']), identifier(rehearsal['run_id'])}
    ids.update(identifier(v['run_id']) for v in ui['viewports'])
    for image in ui['images'].values():
        _check(re.fullmatch(r'[a-zA-Z0-9_-]+\.png', image['path']), 'Invalid capture path')
        yield _entry(ui_dir, image['path'], 'artifacts/ui/', image['sha256'])
        if 'run_id' in image:
            ids.add(identifier(image['run_id']))
    runs = {}
    for name in ('quickstart', 'tle-offline-check', *sorted(ids)):
        directory = root / 'runs' / name
        doc = read_json(_file(directory, 'manifest.json'))
        _check(name not in ids or doc['run_id'] == name, 'Wrong displayed run')
        if name == rehearsal['run_id']:
            config = read_json(_file(directory, doc['config']))
            _check(config['duration_s'] == 60 and doc['terminal_count'] == 8 and
                   set(doc['policy_ids']) == set(rehearsal['policy_ids']) and len(doc['policy_ids']) == 3 and
                   doc['artifacts']['config']['sha256'] == rehearsal['config_sha256'], 'Wrong rehearsal run')
        runs[name] = doc
        yield from _result(store, 'run', directory, doc)
    for purpose, digest in [('research', profiles['paper']['calibration_manifest_hash']),
                            ('tle', profiles['tle']['calibration_manifest_hash']),
                            ('demo', runs['quickstart']['calibration_manifest_hash'])]:
        directory = root / 'calibration' / purpose
        doc = read_json(_file(directory, 'manifest.json'))
        _check(doc['kind'] == 'calibration' and doc['purpose'] == purpose and doc['status'] == 'succeeded',
               'Incomplete calibration: ' + purpose)
        yield from _listed(directory, f'artifacts/calibration/{purpose}/', digest)


def _generated(output):
    for name in _OUTPUT:
        yield _entry(output, name)
    report = _file(output, 'report.md').read_text(encoding='utf-8')
    for name in sorted(set(re.findall(r'!\[[^\n]*?\]\((figures/[\w.-]+\.png)\)', report))):
        yield _entry(output, name)
        if Path(name).stem in ('system-model', 'paper-paired', 'ablation-paired', 'execution-paired'):
            for suffix in ('.svg', '.pdf'):
                yield _entry(output, str(Path(name).with_suffix(suffix)))
    render = read_json(_file(output, 'render.json'))
    for document, prefix in [('paph-defense.pdf', 'slide'), ('report.pdf', 'report')]:
        count = render['pdf_pages'][document]
        for page in range(1, count + 1):
            yield _entry(output, f'previews/{prefix}-{page:0{len(str(count))}d}.png')


_OFFLINE = '''# 离线使用

先在压缩包旁执行 `sha256sum -c submission.zip.sha256`，解压到一个新目录，进入含 pyproject.toml 的包根目录。包内 SHA256SUMS 登记所有展开后的文件（不含校验表自身）；未展开之前不应直接核对该表。

```sh
python scripts/restore_inputs.py --root .
sha256sum -c SHA256SUMS
export PYTHONPATH="$PWD/src"
python -m paph.cli replay artifacts/runs/quickstart --verify
python -m paph.cli replay artifacts/runs/tle-offline-check --verify
python - <<'PY'
from pathlib import Path
from paph.io import read_json
from paph.benchmark.plots import plot_paired
plot_paired(read_json(Path('artifacts/benchmarks/paper/summary.json')), Path('redrawn-paired.png'))
PY
```

恢复器只在包内重建 INPUT_REFERENCES.json 登记的同内容文件，优先硬链接，必要时独占复制，不替换冲突。请勿就地修改已发布输入。回放与重画使用已有锁定依赖环境；本包不包含解释器、系统字体、浏览器或系统软件。
独立审计要求重画的基准 PNG 与登记文件逐字节一致，不只比较像素。Pillow 若链接 zlib-ng 而不是标准 zlib，像素相同也可能因压缩编码不同而校验失败；应在审计进程使用标准 zlib，不要替换基准图或改动其哈希。

原始轨迹、汇总与注册实例见 artifacts/{benchmarks,runs}，独立校准见 artifacts/calibration。data/tle 同时保存冻结身份轴、实际使用的原始 TLE 和获取记录；旧模型数据只在 data/legacy 中。artifacts/ui 保留真实页面和排练记录。源码、fixtures、锁、报告、讲稿、可编辑 PPT 与预览位于包内对应路径。固定的离线演示工具在 tools/anthropic-skills/REVISION/skills/pptx，逐文件清单、许可与第三方声明在 references 下。

仅 MCS-B&P 的固定 CC BY 4.0 原文可随包分发。PreHO、Park、Chou 的本机原件没有打包；请按 references/manifest.json 的 URL 获取指定版本并核对哈希，详见 references/RIGHTS.txt。不要把缺少再分发许可理解为没有取得或阅读原文。
'''.replace('REVISION', SKILL_REVISION)


def _write_archive(output, entries):
    """Stream even unhashed files once; aliases do not exempt an input copy from verification."""
    hashes, physical, aliases = {}, {}, []
    archive = output / 'submission.zip'
    for name in ('submission.zip', 'submission.zip.sha256', 'INPUT_REFERENCES.json', 'SHA256SUMS', 'OFFLINE.md'):
        if (output / name).exists() or (output / name).is_symlink():
            raise FileExistsError(output / name)
    with ExitStack() as cleanup:
        def create(name, data):
            path = output / name
            with path.open('xb') as stream:
                cleanup.callback(path.unlink, missing_ok=True)
                stream.write(data)
            return path

        with archive.open('xb') as stream:
            cleanup.callback(archive.unlink, missing_ok=True)
            with ZipFile(stream, 'w', compression=ZIP_DEFLATED, compresslevel=1, allowZip64=True) as z:
                def add(e):
                    name = _safe(e.name)
                    _check(name not in hashes and name != 'SHA256SUMS', 'Repeated archive name: ' + name)
                    if e.digest is not None:
                        _check(_SHA.fullmatch(e.digest), 'Invalid checksum for ' + name)
                    previous = physical.get(e.digest) if e.shared else None
                    if previous is not None:
                        digest = file_hash(e.path)
                        aliases.append(dict(path=name, source=previous, sha256=digest))
                    else:
                        # Let ZipFile apply the fast compression level to text, especially large event logs.
                        info = name
                        if e.path.suffix in {'.npz', '.png', '.pptx', '.docx', '.pdf'}:
                            info = ZipInfo(name)
                            info.compress_type = ZIP_STORED
                        digestor = sha256()
                        with e.path.open('rb') as src, z.open(info, 'w', force_zip64=True) as dst:
                            while chunk := src.read(1 << 20):
                                digestor.update(chunk)
                                dst.write(chunk)
                        digest = digestor.hexdigest()
                        if e.shared:
                            physical[digest] = name
                    _check(e.digest is None or digest == e.digest, 'SHA-256 mismatch: ' + name)
                    hashes[name] = digest

                for e in entries:
                    add(e)
                for name, data in [('OFFLINE.md', _OFFLINE.encode()), ('INPUT_REFERENCES.json',
                                   (json.dumps({'schema_version': 1, 'aliases': aliases}, indent=2) + '\n').encode())]:
                    add(_Entry(name, create(name, data)))
                checks = ''.join(f'{digest}  {name}\n' for name, digest in sorted(hashes.items())).encode()
                create('SHA256SUMS', checks)
                z.writestr('SHA256SUMS', checks)
        create('submission.zip.sha256', f'{file_hash(archive)}  submission.zip\n'.encode())
        cleanup.pop_all()
    return archive


def package_submission(project: Path, benchmarks: Path, ui_dir: Path, output: Path, evidence: dict, *, skill: Path) -> Path:
    """Finish an unpublished absolute stage. Never overwrite an existing material or checksum."""
    roots = (project, benchmarks, ui_dir, output, skill)
    _check(all(p.is_absolute() and p.is_dir() for p in roots), 'Absolute existing input and stage directories required')
    project, benchmarks, ui_dir, output, skill = (p.resolve(strict=True) for p in roots)
    def entries():
        yield from _sources(project)
        yield from _references(project, skill)
        yield from _dataset(project, evidence)
        yield from _published(benchmarks, ui_dir, evidence)
        yield from _generated(output)
    return _write_archive(output, entries())
