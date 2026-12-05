"""Provenance and gate edges independent of an expensive research publication."""
from pathlib import Path

import pytest

from paph.benchmark.runner import case_specs
from paph.benchmark.statistics import _gates
from paph.io import file_hash, write_json
from paph.materials.evidence import _archive_reference_receipt, _check_gates, _published_runs, _validation_rows
from paph.materials.report import _verdict


def test_last_case_cannot_be_dropped_from_an_internally_consistent_paper_registry(tmp_path):
    specs = case_specs('paper')
    registry = {s.case_id: s.design() for s in specs[:-1]}
    m = dict(case_design=registry, expected_case_ids=list(registry), case_manifests=dict.fromkeys(registry),
             case_manifest_hashes=dict.fromkeys(registry))
    with pytest.raises(ValueError, match='case matrix'):
        _published_runs(tmp_path, m, specs, {})


@pytest.mark.parametrize('change', [{'seed': 3001}, {'scored_s': [0, 600]}])
def test_validation_winner_cannot_be_scored_on_test_seed_or_fitting_window(tmp_path, change):
    plan = dict(validation={'seeds': [101], 'phases_s': [0]}, scenarios=['nominal'], score_from_s=300, duration_s=600)
    trial = dict(policy_id='max_visible', parameters={})
    file = tmp_path / 'metrics.json'
    row = dict(**trial, scenario_id='nominal', seed=101, phase_s=0, scored_s=[300, 600],
               summary={'critical_loss': 0.1, 'p10_satisfaction': 0.85})
    write_json(file, [row | change])
    with pytest.raises(ValueError, match='case or window'):
        _validation_rows(file, [trial | row['summary']], plan)


def test_missing_latency_does_not_hide_strict_fairness_failure_or_become_a_pass():
    rows = []
    for metric, field, ci in [('p10_satisfaction', 'absolute_ci', [0.0, 0.04]),
                              ('critical_loss', 'absolute_ci', [-0.04, 0.001]),
                              ('goodput_bps', 'relative_ci', [-0.02, 0.08]),
                              ('p95_one_way_delay_ms', 'relative_ci', None)]:
        rows.append(dict(scope='overall', policy_id='risk_aware_mpc', baseline_id='max_visible', metric=metric,
                         expected_n=10, n=10 if ci is not None else 0, **{field: ci}))
    timing = [1., 2.]
    gates = _gates('paper', 'succeeded', 'max_visible', rows, timing, True)
    gates['registered_design_matches'] = True
    summary = dict(profile='paper', status='succeeded', strongest_baseline='max_visible', statistics=rows, gates=gates)
    _check_gates(summary, timing)
    text = _verdict(gates)
    assert '3/5 项达标' in text and '未达标项：终端满足率 p10' in text
    assert '不可判定项：已交付 bit 单向时延 p95' in text and '联合判定不可判定' in text
    assert '关键损失' not in text  # its upper bound was equal to the non-inferiority limit
    gates['criteria']['p95_one_way_delay_ms']['status'] = 'passed'
    with pytest.raises(ValueError, match='Gate verdict'):
        _check_gates(summary, timing)


def test_private_original_omission_requires_archive_bound_rights_and_manifest(tmp_path: Path):
    subdir = tmp_path / 'references'
    subdir.mkdir()
    doc = subdir / 'manifest.json'
    rights = subdir / 'RIGHTS.txt'
    rights.write_text('仅供本机阅读的原文：2603.07987v1', encoding='utf-8')
    doc.write_text('{}', encoding='utf-8')
    paper = dict(redistributable=False, id='preho', arxiv_id='2603.07987v1',
                 path='artifacts/reference-originals/2603.07987v1.pdf', sha256='e' * 64, retrieved_utc='2026-12-02T00:00:00Z')
    with pytest.raises(FileNotFoundError):
        _archive_reference_receipt(tmp_path, paper)
    (tmp_path / 'SHA256SUMS').write_text(''.join(f'{file_hash(p)}  references/{p.name}\n' for p in (doc, rights)))
    _archive_reference_receipt(tmp_path, paper)
    with pytest.raises(ValueError, match='without provenance'):
        _archive_reference_receipt(tmp_path, paper | {'redistributable': True})
    doc.write_text('{"changed":true}', encoding='utf-8')
    with pytest.raises(ValueError, match='reference metadata'):
        _archive_reference_receipt(tmp_path, paper)
