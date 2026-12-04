"""Build editable course materials locally; publish only after every conversion succeeds."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import UUID
from zipfile import ZipFile

from paph.io import file_hash, member, publication, read_json, write_json


SKILL_REVISION = 'e4bb5d960d87126ff3b3a8af1a104b7db67560ba'
_PREVIEW_DPI = 150


def _command(args, *, cwd: Path, env=None, timeout=120) -> str:
    try:
        result = subprocess.run(args, cwd=cwd, env=env, timeout=timeout, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, errors='replace', check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f'{Path(args[0]).name} did not finish within {timeout} s') from exc
    if result.returncode:
        raise ValueError(f'{Path(args[0]).name} failed (exit {result.returncode}):\n{result.stdout[-5000:]}')
    return result.stdout


def _skill(project: Path) -> Path:
    rel = Path('anthropic-skills', SKILL_REVISION, 'skills', 'pptx')
    skill = next((project / source / rel for source in ('tools', '.tools') if (project / source / rel).is_dir()), None)
    if skill is None:
        raise ValueError('Missing pinned slide tools; see references/RIGHTS.txt')
    checks = member(project, 'references/pptx-skill.sha256').read_text().splitlines()
    for line in checks:
        digest, name = line.split('  ', 1)
        if file_hash(member(skill, name)) != digest:
            raise ValueError(f'Pinned slide tool mismatch: {name}')
    return skill


def _demo(project, benchmarks, ui_dir, evidence, stage):
    rehearsal = read_json(member(ui_dir, 'rehearsal.json'))
    if (rehearsal['schema_version'] != 1 or not 0 < rehearsal['wall_s'] <= rehearsal['limit_s'] == 420 or
            set(rehearsal['policy_ids']) != {'strongest_signal', 'coordinated_nominal', 'risk_aware_mpc'} or
            rehearsal['verified']['status'] != 'succeeded' or
            rehearsal['verified']['verified'] is not True or rehearsal['verified']['policy_count'] != 3 or
            not re.fullmatch(r'[a-f0-9]{64}', rehearsal['zip_sha256']) or
            len(rehearsal['steps']) != 5 or not all(0 < s['elapsed_s'] <= rehearsal['wall_s'] for s in rehearsal['steps']) or
            rehearsal['fixture_run_id'] != evidence['ui']['run_id'] or
            any(rehearsal[k + '_id'] != evidence['profiles'][k]['manifest']['benchmark_id'] for k in ('paper', 'ablation'))):
        raise ValueError('Rehearsal does not bind this study, replay or seven-minute budget')
    run_root = benchmarks.parent / 'runs' / str(UUID(rehearsal['run_id']))
    run = read_json(member(run_root, 'manifest.json'))
    config = member(run_root, run['config'])
    cfg = read_json(config)
    digest = run['artifacts']['config']['sha256']
    if (run['run_id'] != rehearsal['run_id'] or run['status'] != 'succeeded' or run['terminal_count'] != 8
            or cfg['duration_s'] != 60 or sorted(run['policy_ids']) != sorted(rehearsal['policy_ids'])
            or file_hash(config) != digest or rehearsal['config_sha256'] != digest):
        raise ValueError('Rehearsal configuration differs from the completed 60 s / 8 UE run')
    guide = member(project, 'presentation/demo-guide.md').read_text(encoding='utf-8').rstrip()
    lines = [guide, '', '## 本次实际操作记录', '',
             f"60 s / 8 UE 在线运行 `{rehearsal['run_id']}`；已保存的确认失败示例 `{rehearsal['fixture_run_id']}`。",
             f"浏览器操作、下载及 CLI 校验共 {rehearsal['wall_s']:.1f} s；这是技术操作排练，不是讲稿朗读计时。", '',
             '| 阶段 | 实测操作耗时（s） |', '|---|---:|',
             *(f"| {i}. {step['name']} | {step['elapsed_s']:.2f} |" for i, step in enumerate(rehearsal['steps'], 1)), '',
             f"ZIP SHA-256：`{rehearsal['zip_sha256']}`。已解析配置 SHA-256：`{rehearsal['config_sha256']}`。", '']
    (stage / 'demo.md').write_text('\n'.join(lines), encoding='utf-8')


def _render_documents(stage: Path, skill: Path, documents: tuple[tuple[str, str], ...]) -> dict[str, int]:
    for font in ('Noto Serif CJK SC', 'Noto Sans CJK SC'):
        if font not in _command(['fc-match', '-f', '%{family}', font], cwd=stage):
            raise ValueError(f'Rendering requires the project font: {font}')
    previews = stage / 'previews'
    previews.mkdir()
    pages = {}
    with TemporaryDirectory(prefix='paph-office-') as profile:
        for filename, prefix in documents:
            doc = member(stage, filename)
            _command([sys.executable, skill / 'scripts/office/soffice.py', '-env:UserInstallation=' + Path(profile).as_uri(),
                      '--headless', '--convert-to', 'pdf', '--outdir', stage, doc], cwd=stage)
            pdf = member(stage, doc.with_suffix('.pdf').name)
            info = _command(['pdfinfo', pdf], cwd=stage, env={**os.environ, 'LC_ALL': 'C'})
            match = re.search(r'^Pages:\s+([1-9]\d*)\s*$', info, re.M)
            if match is None:
                raise ValueError(f'Cannot count rendered pages in {pdf.name}')
            count = int(match.group(1))
            _command(['pdftoppm', '-png', '-r', str(_PREVIEW_DPI), pdf, previews / prefix], cwd=stage)
            for page in range(1, count + 1):
                member(previews, f'{prefix}-{page:0{len(str(count))}d}.png')
            pages[pdf.name] = count
    return pages


def _render_receipt(stage: Path, scope: str, pages: dict[str, int], **checks) -> None:
    write_json(stage / 'render.json', {'scope': scope, 'pdf_pages': pages, 'preview_dpi': _PREVIEW_DPI,
               'skill_revision': SKILL_REVISION, 'soffice': _command(['soffice', '--version'], cwd=stage).strip(), **checks})


def _render(stage: Path, skill: Path, evidence: dict) -> None:
    from defusedxml import ElementTree
    from pptx import Presentation

    scripts = skill / 'scripts'
    deck = member(stage, 'paph-defense.pptx')
    _command([sys.executable, scripts / 'office' / 'validate.py', deck], cwd=stage)
    extracted = _command([sys.executable, scripts / 'slide_text.py', deck], cwd=stage)
    (stage / 'slides-and-notes.md').write_text(extracted, encoding='utf-8')
    presentation = Presentation(deck)
    slides = list(presentation.slides)
    if len(slides) != 14 or not all(s.has_notes_slide and s.notes_slide.notes_text_frame is not None
                                    and s.notes_slide.notes_text_frame.text.strip() for s in slides):
        raise ValueError('Expected ten main slides and four appendices, each with speaker notes')
    with ZipFile(deck) as archive:
        charts = [name for name in archive.namelist() if re.fullmatch(r'ppt/charts/chart\d+\.xml', name)]
        bars = sum(len(ElementTree.fromstring(archive.read(name)).findall(
            './/{http://schemas.openxmlformats.org/drawingml/2006/chart}errBars')) for name in charts)
    if not charts or (any(s['absolute_ci'] is not None for s in evidence['profiles']['paper']['summary']['statistics']) and not bars):
        raise ValueError('Research slides require editable native charts and applicable confidence intervals')
    pages = _render_documents(stage, skill, (('paph-defense.pptx', 'slide'), ('report.docx', 'report')))
    if pages['paph-defense.pdf'] != len(slides):
        raise ValueError('Rendered presentation is truncated')
    _render_receipt(stage, 'OOXML + LibreOffice/Poppler; not a PowerPoint device test', pages,
                    slides_with_notes=len(slides), native_charts=len(charts), native_error_bars=bars,
                    slide_text_sha256=sha256(extracted.encode()).hexdigest())


def build_materials(benchmarks: Path, output: Path, *, project: Path, ui_dir: Path,
                    timing_followup: Path | None = None, report_only: bool = False) -> Path:
    """Publish a standalone report, a timing refresh, or the full offline delivery."""
    from paph.materials.evidence import load_evidence
    from paph.materials.report import write_report
    from paph.materials.report_sources import copy_report_sources

    project = Path(project).resolve(strict=True)
    benchmarks, ui_dir = Path(benchmarks).resolve(strict=True), Path(ui_dir).resolve(strict=True)
    output = Path(output).resolve()
    followup = Path(timing_followup).resolve(strict=True) if timing_followup is not None else None
    inputs = (benchmarks, ui_dir,
              *(benchmarks.parent / p for p in ('runs', 'calibration', 'local-jobs', 'optimizations', 'reference-originals')),
              *(project / p for p in ('src', 'frontend', 'presentation', 'references', 'data', 'tools', '.tools')))
    if any(output.is_relative_to(p) for p in inputs):
        raise ValueError('Place the output outside all input trees, e.g. artifacts/submission')
    with publication(output) as stage:
        evidence = load_evidence(benchmarks, project, ui_dir, timing_followup=followup)
        skill = _skill(project)
        if not report_only:
            _demo(project, benchmarks, ui_dir, evidence, stage)
        write_json(stage / 'defense-evidence.json', evidence)
        links = copy_report_sources(stage, project, benchmarks, ui_dir, evidence) if report_only else None
        write_report(evidence, ui_dir, stage, link_root=project if report_only or followup is not None else None,
                     source_links=links)
        if report_only:
            pages = _render_documents(stage, skill, (('report.docx', 'report'),))
            _render_receipt(stage, 'DOCX + LibreOffice/Poppler', pages)
            (stage / 'SHA256SUMS').write_text(''.join(
                f'{file_hash(p)}  {p.relative_to(stage).as_posix()}\n'
                for p in sorted(stage.rglob('*')) if p.is_file()), encoding='utf-8')
            return output
        _command(['npm', 'run', 'build', '--workspace', 'presentation', '--', '--benchmark', benchmarks,
                  '--output', stage / 'paph-defense.pptx', '--project', project, '--ui', ui_dir,
                  *(['--timing-followup', followup] if followup is not None else [])], cwd=project,
                 env={**os.environ, 'PAPH_PYTHON': sys.executable, 'UV_OFFLINE': '1', 'npm_config_offline': 'true'}, timeout=None)
        member(stage, 'talk.md')
        _render(stage, skill, evidence)
        if followup is None:
            from paph.materials.archive import package_submission
            package_submission(project, benchmarks, ui_dir, stage, evidence, skill=skill)
    return output / 'submission.zip' if followup is None else output
