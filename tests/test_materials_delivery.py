from hashlib import sha256
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

import paph
from paph.cli import main
from paph.io import write_json
from paph.materials.build import _demo
from paph.simulation.artifacts import provenance


SCRIPT = Path(__file__).parents[1] / 'scripts' / 'verify_offline.py'
VERIFY = runpy.run_path(str(SCRIPT))


def _bound_registry(root):
    current = provenance()
    fingerprints = {k: current[k] for k in ('code_hash', 'dependency_hash')}
    for profile in ('paper', 'ablation', 'scaling', 'tle'):
        directory = root / profile
        directory.mkdir(parents=True)
        write_json(directory / 'manifest.json', dict(schema_version=2, kind='benchmark', status='succeeded',
                                                      profile=profile, benchmark_id=f'id-{profile}', **fingerprints))
    return fingerprints


@pytest.mark.parametrize('profile', ['paper', 'ablation', 'scaling', 'tle'])
@pytest.mark.parametrize('key', ['code_hash', 'dependency_hash'])
def test_one_study_with_different_provenance_prevents_offline_receipt(tmp_path, profile, key):
    _bound_registry(tmp_path)
    path = tmp_path / profile / 'manifest.json'
    write_json(path, json.loads(path.read_bytes()) | {key: '0' * 64})
    with pytest.raises(ValueError, match=f'{profile} {key} differs'):
        VERIFY['_bound_studies'](tmp_path)


def test_relocated_audit_rejects_replaced_unexecuted_planner_before_replay(tmp_path):
    bench = tmp_path / 'artifacts/benchmarks'
    hashes = _bound_registry(bench)
    shutil.copytree(Path(paph.__file__).parent, tmp_path / 'src/paph', ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path / 'scripts').mkdir()
    shutil.copyfile(SCRIPT, tmp_path / 'scripts/verify_offline.py')
    setup = ("import json,runpy,sys;from pathlib import Path;"
             "sys.path.insert(0,str(Path('src').resolve()));v=runpy.run_path('scripts/verify_offline.py');")
    def isolated(code):
        return subprocess.run([sys.executable, '-IB', '-c', setup + code], cwd=tmp_path, text=True, capture_output=True)
    result = isolated("print(json.dumps(v['_bound_studies'](Path('artifacts/benchmarks'))[1]))")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {**hashes, 'benchmark_ids': {p: 'id-' + p for p in ('paper', 'ablation', 'scaling', 'tle')}}
    with (tmp_path / 'src/paph/planning/paths.py').open('a') as planner:
        planner.write("\ndef generate_paths(*args, **kwargs):\n    raise RuntimeError('replaced planner')\n")
    result = isolated("v['_numerical_audit'](Path('redraw.png'))")
    assert result.returncode != 0 and 'paper code_hash differs' in result.stderr
    assert not (tmp_path / 'redraw.png').exists()


def test_independent_archive_audits_the_replayed_run_and_redrawn_png(tmp_path):
    from uuid import uuid4
    from paph.benchmark.cases import execute_case
    from paph.benchmark.plots import plot_paired
    from paph.config import scenario_config
    from paph.io import file_hash, read_json
    from paph.materials.archive import _Entry, _write_archive
    from paph.simulation.artifacts import verify

    source = tmp_path / 'test package'
    store = source / 'artifacts'
    _bound_registry(store / 'benchmarks')
    shutil.copytree(Path(paph.__file__).parent, source / 'src/paph', ignore=shutil.ignore_patterns('__pycache__'))
    (source / 'scripts').mkdir()
    for script in (SCRIPT, SCRIPT.with_name('restore_inputs.py')):
        shutil.copyfile(script, source / 'scripts' / script.name)
    run_id = str(uuid4())
    run = store / 'runs' / run_id
    execute_case(scenario_config('tiny', overrides={'duration_s': 2, 'dt_plan': 1}),
                 ['strongest_signal', 'max_visible', 'weighted_myopic'], run, run_id=run_id)
    (store / 'ui').mkdir()
    write_json(store / 'ui/rehearsal.json', dict(run_id=run_id, paper_id='id-paper', verified=verify(run)))
    paper = store / 'benchmarks/paper'
    summary = dict(profile='paper', status='succeeded', statistics=[dict(
        scope='overall', metric='p10_satisfaction', n=10, expected_n=10, variant='main', baseline_variant='main',
        policy_id='risk_aware_mpc', baseline_id='max_visible', absolute_diff=0, absolute_ci=[0, 0])])
    write_json(paper / 'summary.json', summary)
    figure = paper / 'paired.png'
    plot_paired(summary, figure)
    write_json(paper / 'manifest.json', read_json(paper / 'manifest.json') | {'summary_artifacts': {
        'summary': {'path': 'summary.json'}, 'paired_figure': {'path': figure.name, 'sha256': file_hash(figure)}}})
    stage = tmp_path / 'relocated package'
    stage.mkdir()
    archive = _write_archive(stage, (_Entry(p.relative_to(source).as_posix(), p)
                                     for p in sorted(source.rglob('*')) if p.is_file()))
    receipt = VERIFY['audit'](archive, file_hash(archive))
    assert receipt['run_id'] == run_id and receipt['verified']['policy_count'] == 3
    assert receipt['paired_figure_sha256'] == file_hash(figure)


@pytest.mark.parametrize('mode', [[], ['--report-only']], ids=['full', 'report-only'])
def test_smoke_under_paper_name_cannot_publish_manuscript(tmp_path, capsys, mode):
    bench, ui, output = (tmp_path / name for name in ('benchmarks', 'ui', 'submission'))
    (bench / 'paper').mkdir(parents=True)
    ui.mkdir()
    write_json(bench / 'paper/manifest.json', dict(schema_version=2, kind='benchmark', profile='smoke', status='succeeded'))
    assert main(['materials', *mode, '--benchmark', str(bench), '--ui', str(ui), '--project', str(tmp_path), '--output', str(output)]) == 2
    assert 'Wrong or incomplete profile' in capsys.readouterr().err
    assert not list(tmp_path.glob('*submission*'))


@pytest.mark.parametrize(('cloud_s', 'expected'), [(9.8, '通过'), (10., '未通过'), (10.2, '未通过')])
def test_conditional_verdict_carries_its_conversion_in_word_and_markdown(tmp_path, cloud_s, expected):
    from docx import Document
    from paph.materials.report import _Manuscript, _planning_estimate

    report = _Manuscript(tmp_path)
    estimate = cloud_s / 2
    _planning_estimate(report, dict(cloud_gate=dict(value=cloud_s, operator='<', threshold=5, status='failed'),
                                    assumed_speedup=2, estimated_p95_s=estimate, estimate_below_threshold=estimate < 5))
    report.save()
    verdict, note = Document(tmp_path / 'report.docx').paragraphs[-2:]
    assert verdict.text.endswith('　' + expected + '*') and verdict.runs[-1].font.superscript
    assert verdict.paragraph_format.keep_with_next and note.text.startswith('* 换算后：')
    assert f'{cloud_s:.2f} s ÷ 2.00 = {estimate:.2f} s' in note.text
    assert f'{expected}<sup>*</sup>\n\n\\* 换算后：' in (tmp_path / 'report.md').read_text()


@pytest.mark.parametrize('change', [{'wall_s': 420.1}, {'fixture_run_id': 'different'}, {'ablation_id': 'different'},
                                    {'policy_ids': ['max_visible'] * 3}, {'verified': {'status': 'incomplete'}}])
def test_rehearsal_cannot_be_substituted_or_reported_in_budget(tmp_path, change):
    evidence = dict(ui={'run_id': 'fixture'}, profiles={p: {'manifest': {'benchmark_id': p}} for p in ('paper', 'ablation')})
    rehearsal = dict(schema_version=1, wall_s=50., limit_s=420, steps=[{'elapsed_s': 10}] * 5, fixture_run_id='fixture',
                     policy_ids=['strongest_signal', 'coordinated_nominal', 'risk_aware_mpc'], paper_id='paper',
                     ablation_id='ablation', verified={'status': 'succeeded', 'verified': True, 'policy_count': 3}, zip_sha256='0' * 64)
    write_json(tmp_path / 'rehearsal.json', rehearsal | change)
    with pytest.raises(ValueError, match='seven-minute'):
        _demo(tmp_path, tmp_path, tmp_path, evidence, tmp_path)
    assert not (tmp_path / 'demo.md').exists()


def archive_at(path, payloads, hashes):
    with ZipFile(path, 'w') as z:
        for k, v in payloads.items():
            z.writestr(k, v)
        z.writestr('SHA256SUMS', ''.join(f'{h}  {k}\n' for k, h in hashes.items()))


def test_independent_extraction_binds_input_aliases_to_checked_bytes(tmp_path):
    data = b'input'; digest = sha256(data).hexdigest()
    refs = json.dumps({'schema_version': 1, 'aliases': [{'path': 'cases/b/input', 'source': 'cases/a/input', 'sha256': digest}]}).encode()
    payloads = {'INPUT_REFERENCES.json': refs, 'cases/a/input': data}
    hashes = {k: sha256(v).hexdigest() for k, v in payloads.items()} | {'cases/b/input': digest}
    z = tmp_path / 'package.zip'
    archive_at(z, payloads, hashes)
    tree = tmp_path / 'independent root'; tree.mkdir()
    recorded, aliases = VERIFY['_extract'](z, tree)
    assert recorded == hashes and aliases == {'cases/b/input'}
    assert (tree / 'cases/a/input').read_bytes() == data and not (tree / 'cases/b/input').exists()


@pytest.mark.parametrize('problem', ['unlisted', 'wrong-bytes', 'missing-member', 'extra-alias', 'escape'])
def test_offline_verify_rejects_zip_before_executing_its_code(tmp_path, problem):
    data = b'input'; digest = sha256(data).hexdigest()
    pairs = [{'path': 'unlisted/alias', 'source': 'cases/input', 'sha256': digest}] if problem == 'extra-alias' else []
    refs = json.dumps({'schema_version': 1, 'aliases': pairs}).encode()
    payloads = {'INPUT_REFERENCES.json': refs, 'cases/input': data}
    hashes = {k: sha256(v).hexdigest() for k, v in payloads.items()}
    if problem == 'unlisted':
        payloads['private-unlisted.txt'] = b'foreign member'
    elif problem == 'wrong-bytes':
        payloads['cases/input'] = b'corrupt'
    elif problem == 'missing-member':
        hashes['not-present'] = digest
    elif problem == 'escape':
        payloads['../outside'] = data
    z = tmp_path / 'package.zip'
    archive_at(z, payloads, hashes)
    with pytest.raises(ValueError):
        VERIFY['audit'](z, sha256(z.read_bytes()).hexdigest(), tmp_path)
    assert not (tmp_path / 'outside').exists() and not list(tmp_path.glob('paph-offline-*'))
