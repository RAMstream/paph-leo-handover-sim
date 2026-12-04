"""Portable reading edition: only cited numerical sources and the observed UI, not the store."""
from os.path import relpath
from pathlib import Path
from shutil import copyfile

from paph.io import file_hash, member, read_json, write_json


def copy_report_sources(stage: Path, project: Path, benchmarks: Path, ui_dir: Path, evidence: dict) -> dict[str, str]:
    """Bind portable links to the exact input bytes previously accepted by load_evidence."""
    sources = stage / 'sources'
    sources.mkdir()
    records = {}

    def copy(root, rel, name, origin, digest):
        source = member(root, rel)
        dest = sources / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source, dest)
        actual = file_hash(dest)
        if digest is not None and actual != digest:
            raise ValueError(f'Report source changed since verification: {origin}')
        records[origin] = {'path': name, 'sha256': actual}
        return dest

    selected = {'paper': ('statistics', 'policy_metrics'), 'ablation': ('statistics', 'policy_metrics'),
                'scaling': ('scaling_samples',), 'tle': ('statistics',)}
    for profile, keys in selected.items():
        data = evidence['profiles'][profile]
        root = benchmarks / profile
        origin = f'artifacts/benchmarks/{profile}/'
        copy(root, 'manifest.json', f'{profile}/manifest.json', origin + 'manifest.json', data['manifest_sha256'])
        for key in keys:
            entry = data['manifest']['summary_artifacts'][key]
            copy(root, entry['path'], f'{profile}/{key}.csv', origin + entry['path'], entry['sha256'])

    # The worked ledger example uses the same deterministic first risk-policy case as the text.
    paper = evidence['profiles']['paper']
    first = worked_case(paper['summary']['rows'])
    cid = first['case_id']
    case_rel = paper['manifest']['case_manifests'][cid]
    case_origin = 'artifacts/benchmarks/paper/'
    case = copy(benchmarks / 'paper', case_rel, 'paper/example/manifest.json', case_origin + case_rel,
                paper['manifest']['case_manifest_hashes'][cid])
    entry = read_json(case)['artifacts']['summary:' + first['policy_id']]
    if str(Path(case_rel).parent / entry['path']) != first['summary']:
        raise ValueError('Example ledger does not match the published case')
    copy(benchmarks / 'paper', first['summary'], 'paper/example/summary.json', case_origin + first['summary'], entry['sha256'])

    if timing := evidence.get('timing_followup'):
        for key in ('cloud_manifest', 'laptop_context'):
            entry = timing[key]
            copy(project, entry['path'], f'timing/{key}.json', entry['path'], entry['sha256'])

    ui = evidence['ui']
    original = Path(relpath(ui_dir, project)).as_posix()
    destination = copy(ui_dir, 'manifest.json', 'ui/manifest.json', original + '/manifest.json', None)
    if read_json(destination) != ui:
        raise ValueError('UI manifest changed since verification')
    for entry in ui['images'].values():
        # Retain the image paths used by the UI manifest. member() checks their containment.
        rel = entry['path']
        copy(ui_dir, rel, 'ui/' + rel, original + '/' + rel, entry['sha256'])

    write_json(sources / 'manifest.json', {'schema_version': 1, 'scope': 'cited report sources, not full runs', 'files': records})
    return {origin: 'sources/' + e['path'] for origin, e in records.items()} | {'sources/manifest.json': 'sources/manifest.json'}


def worked_case(rows):
    return min((r for r in rows if r['policy_id'] == 'risk_aware_mpc'), key=lambda r: (r['seed'], r['scenario_id']))
