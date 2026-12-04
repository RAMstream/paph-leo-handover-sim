import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_locked_wheel_runs_tiny_outside_checkout(tmp_path):
    env = {**os.environ, 'UV_OFFLINE': '1', 'UV_LINK_MODE': 'copy', 'PYTHONNOUSERSITE': '1'}
    env.pop('PYTHONPATH', None)
    env.pop('VIRTUAL_ENV', None)

    def run(*command, cwd=tmp_path):
        return subprocess.run(command, env=env, cwd=cwd, capture_output=True, text=True, check=True)

    wheelhouse = tmp_path / 'wheels'
    deps = tmp_path / 'requirements-locked.txt'
    run('uv', 'export', '--frozen', '--no-dev', '--no-emit-project', '--output-file', str(deps), cwd=ROOT)
    run('uv', 'build', '--wheel', '--no-build-isolation', '--python', sys.executable, '--out-dir', str(wheelhouse), cwd=ROOT)
    environment = tmp_path / 'venv'
    run('uv', 'venv', '--python', sys.executable, str(environment))
    executable = str(environment / 'bin/python')
    run('uv', 'pip', 'sync', '--python', executable, str(deps))
    (wheel,) = wheelhouse.glob('*.whl')
    run('uv', 'pip', 'install', '--no-deps', '--python', executable, str(wheel))
    paph = str(environment / 'bin/paph')
    cfg = json.loads(run(paph, 'config', '--scenario', 'tiny').stdout)
    assert cfg['duration_s'] == 20 and len(cfg['terminals']) == 2
    output = tmp_path / 'experiment'
    run(paph, 'simulate', '--scenario', 'tiny', '--duration', '20', '--terminals', '2',
        '--policies', 'strongest_signal', '--output', str(output))
    report = json.loads(run(paph, 'replay', str(output), '--verify').stdout)
    assert report['verified'] and report['run_count'] == report['policy_count'] == 1
    summary = json.loads((output / 'policies/strongest_signal/summary.json').read_bytes())
    assert summary['duration_s'] == 20 and summary['goodput_bps'] > 0
    assert summary['constraint_violation_count'] == 0
