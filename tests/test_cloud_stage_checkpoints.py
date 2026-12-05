"""Durable supervisor receipts require real publications, not a completed observer event."""
import importlib.util
from pathlib import Path
import os
import subprocess
import sys

import pytest

from paph.benchmark import runner
from paph.benchmark.statistics import summarize_benchmark
from paph.io import file_hash, member, read_json, write_json
from paph.simulation.artifacts import verify


if sys.platform != 'linux':
    pytest.skip('Linux cloud supervisor', allow_module_level=True)

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
spec = importlib.util.spec_from_file_location('cloud_stages', SCRIPTS / 'cloud_job/stages.py')
stages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stages)


def attempt(ledger, path, *, resume):
    path.mkdir()
    return stages.StageLedger(ledger, path, resume)


def test_later_failure_resume_keeps_real_publication_and_refuses_changed_trace(tmp_path, monkeypatch):
    # Only the test's in-memory smoke schedule is shortened. All files, timing,
    # summaries and both verifies come from the production writer/readers.
    base = runner._profile('smoke')
    plan = dict(base, cases=[dict(base['cases'][0], seeds=[1], duration_s=2, policies=['strongest_signal', 'risk_aware_mpc'])])
    monkeypatch.setattr(runner, '_profile', lambda profile: plan)
    monkeypatch.setenv('PAPH_JOBS', '1')
    ledger = tmp_path / 'ledger'
    ledger.mkdir()
    first = attempt(ledger, tmp_path / 'first', resume=False)
    inputs = dict(profile='smoke', design=plan)
    stage = 'benchmark-smoke'
    root = tmp_path / 'published'
    before = first.begin(stage, inputs, published=False)
    candidate = stages.work_output(ledger, stage, inputs)
    manifest = runner.benchmark('smoke', candidate)
    cid, = manifest['case_manifests']
    child = stages.check_case(candidate, manifest, runner.case_specs('smoke')[0], read_json(candidate / 'calibration/selection.json'))
    trace = Path(manifest['case_manifests'][cid]).parent / child['artifacts']['trace:strongest_signal']['path']
    original_inode = (candidate / trace).stat().st_ino
    evidence = dict(manifest_sha256=file_hash(candidate / 'manifest.json'), benchmark_id=manifest['benchmark_id'])
    stages.promote(candidate, root)
    published = first.finish(stage, inputs, evidence, before)
    summary_stage = 'summarize-smoke'
    summary_inputs = dict(publication=published)
    first.begin(summary_stage, summary_inputs)
    source = member(root, manifest['summary_artifacts']['statistics']['path'])
    intact = source.read_bytes()
    source.write_bytes(intact + b'bad\n')
    with pytest.raises(ValueError, match='summary hash mismatch') as exc:
        stages.checked_summary(root, manifest)
    stages.attempt_receipt(first.attempt, summary_stage, 'failed', error=str(exc.value))
    assert not (ledger / 'stages/summarize-smoke.receipt.json').exists()
    assert not (first.attempt / 'checkpoints/replay-smoke.receipt.json').exists()
    old = (first.attempt / 'checkpoints/summarize-smoke.receipt.json').read_bytes()

    source.write_bytes(intact)
    second = attempt(ledger, tmp_path / 'second', resume=True)
    prior = second.begin(stage, inputs, published=True)
    stages.verify_published_bytes(root, manifest)
    assert second.finish(stage, inputs, evidence, prior) == published
    assert (root / trace).stat().st_ino == original_inode
    assert read_json(second.attempt / 'checkpoints/benchmark-smoke.receipt.json')['revalidated']
    prior = second.begin(summary_stage, summary_inputs)
    assert prior is None  # failure is not a reusable outcome
    summarize_benchmark(root)
    summary = stages.checked_summary(root, read_json(root / 'manifest.json'))
    summary_id = second.finish(summary_stage, summary_inputs, summary, prior)
    replay_inputs = dict(summary=summary_id, manifest_sha256=file_hash(root / 'manifest.json'))
    prior = second.begin('replay-smoke', replay_inputs)
    result = verify(root)
    assert result == dict(kind='benchmark', status='succeeded', rerun=False, verified=True, run_count=1, policy_count=2)
    second.finish('replay-smoke', replay_inputs, result, prior)
    assert (first.attempt / 'checkpoints/summarize-smoke.receipt.json').read_bytes() == old

    third = attempt(ledger, tmp_path / 'third', resume=True)
    assert third.begin('replay-smoke', replay_inputs)['evidence'] == result
    with (root / trace).open('ab') as dest:
        dest.write(b'changed after successful replay')
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        stages.verify_published_bytes(root, manifest)
    assert not (third.attempt / 'checkpoints/replay-smoke.receipt.json').exists()


def test_lost_output_changed_input_or_modified_receipt_never_authorizes_resume(tmp_path):
    ledger = tmp_path / 'ledger'
    ledger.mkdir()
    stage = 'fixture-calibration'
    inputs = dict(lock_sha256=file_hash(SCRIPTS.parent / 'uv.lock'))
    output = SCRIPTS.parent / 'src/paph/resources/fixtures/calibration/manifest.json'
    evidence = dict(manifest_sha256=file_hash(output))
    first = attempt(ledger, tmp_path / 'first', resume=False)
    first.finish(stage, inputs, evidence, first.begin(stage, inputs, published=False))
    receipt = ledger / 'stages' / (stage + '.receipt.json')
    second = attempt(ledger, tmp_path / 'second', resume=True)
    with pytest.raises(ValueError, match='output missing'):
        second.begin(stage, inputs, published=False)
    with pytest.raises(ValueError, match='input binding mismatch'):
        second.begin(stage, dict(lock_sha256='other'), published=True)
    record = read_json(receipt)
    record['evidence']['manifest_sha256'] = '0' * 64
    write_json(receipt, record)
    with pytest.raises(ValueError, match='damaged or mismatched'):
        second.begin(stage, inputs, published=True)
    assert not (second.attempt / 'checkpoints').exists()


def test_failed_capacity_attempt_has_failure_receipt_but_no_reusable_completion(tmp_path):
    (tmp_path / 'scripts').symlink_to(SCRIPTS, target_is_directory=True)
    run = tmp_path / 'attempt'
    env = {k: v for k, v in os.environ.items() if not k.startswith('PAPH_')}
    env.update(PAPH_RUN_DIR=str(run), PAPH_PYTHON=sys.executable, PAPH_JOBS=str(len(os.sched_getaffinity(0)) + 1))
    result = subprocess.run(['bash', 'scripts/cloud_job/run.sh'], cwd=tmp_path, env=env, capture_output=True, timeout=10)
    receipt = read_json(run / 'checkpoints/preflight.receipt.json')
    assert result.returncode and receipt['status'] == 'failed' and 'insufficient CPU' in receipt['error']
    assert read_json(run / 'state.json')['completed_stages'] == []
    assert not (tmp_path / 'artifacts/.cloud-job/stages/preflight.receipt.json').exists()
