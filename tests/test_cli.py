import json
from importlib.resources import files
from pathlib import Path

import pytest

from paph.cli import main


def test_missing_calibration_rejected_before_any_publication(tmp_path, capsys):
    target = tmp_path / 'run'
    assert main(['simulate', '--scenario', 'tiny', '--policies', 'risk_aware_mpc', '--output', str(target)]) == 2
    assert 'calibration' in capsys.readouterr().err
    assert not target.exists()


def test_invalid_policy_list_and_unknown_override_fail_closed(tmp_path):
    output = tmp_path / 'run'
    for policy_list in ('strongest_signal,strongest_signal', 'not_registered'):
        with pytest.raises(SystemExit) as exc:
            main(['simulate', '--scenario', 'tiny', '--policies', policy_list, '--output', str(output)])
        assert exc.value.code == 2
    config = tmp_path / 'experiment.yaml'
    config.write_text('scenario_id: tiny\nmisspelled_parameter: 0\n')
    assert main(['simulate', '--config', str(config), '--output', str(output)]) == 2
    assert not output.exists()


def test_deterministic_rerun_and_output_is_not_overwritten(tmp_path):
    target = tmp_path / 'paired'
    fixture = Path(str(files('paph').joinpath('resources', 'fixtures', 'calibration')))
    args = ['simulate', '--scenario-id', 'tiny', '--policy-ids', 'strongest_signal,risk_aware_mpc',
            '--duration-s', '2', '--terminal-count', '2', '--seed', '9', '--horizon-steps', '1',
            '--candidate-limit', '2', '--orbit-dataset-id', 'fixture', '--calibration', str(fixture),
            '--output', str(target)]
    assert main(args) == 0
    manifest_bytes = (target / 'manifest.json').read_bytes()
    assert json.loads(manifest_bytes)['status'] == 'succeeded'
    assert main(['replay', str(target), '--verify', '--rerun']) == 0
    assert main(args) == 2
    assert (target / 'manifest.json').read_bytes() == manifest_bytes
