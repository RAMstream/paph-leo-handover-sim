import json
from collections import Counter
from pathlib import Path

import pytest
from pydantic import ValidationError

from paph.config import ExperimentConfig, load_config, scenario_config, scenario_ids


def test_population_and_fixture_do_not_depend_on_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = load_config()
    assert len(base.sites) == 4
    assert Counter(t.site_id for t in base.terminals) == {s.id: 8 for s in base.sites}
    assert base.constellation.num_planes * base.constellation.sats_per_plane == 864
    tiny = scenario_config('tiny')
    assert tiny.orbit_dataset_id == 'fixture'
    assert len(tiny.sites) == len(tiny.terminals) == 2
    assert tiny.duration_s == 20
    assert load_config() == base
    assert set(scenario_ids()) == {'tiny', 'nominal', 'hotspot', 'congestion', 'rain', 'gateway'}


def test_exogenous_scenario_changes_are_explicit():
    cfg = scenario_config('hotspot', terminal_count=8)
    assert cfg.scenario.hotspot_fraction == 0.75
    assert sum(t.site_id == cfg.sites[0].id for t in cfg.terminals) == 6
    cfg = scenario_config('congestion')
    assert (cfg.scenario.start_fraction, cfg.scenario.end_fraction, cfg.scenario.traffic_multiplier) == (0.4, 0.6, 2)
    assert scenario_config('rain').scenario.rain_attenuation_db == 8
    gateway = scenario_config('gateway').scenario
    assert (gateway.gateway_id, gateway.gateway_capacity_bps) == ('GW-North', 5_000_000)
    # Changing future event magnitude does not change any selector parameter.
    assert scenario_config('gateway').selector_config() == cfg.selector_config()
    public_fields = cfg.selector_config().model_dump()
    assert {'scenario', 'scenario_id', 'phase_s', 'constellation'}.isdisjoint(public_fields)


def test_reordered_yaml_axes_have_same_json_and_cannot_be_mutated():
    base = scenario_config('tiny')
    data = base.model_dump(mode='json')
    for key in ('sites', 'terminals', 'gateways'):
        data[key].reverse()
    restored = ExperimentConfig.model_validate(data)
    assert restored.model_dump(mode='json') == base.model_dump(mode='json')
    assert json.loads(restored.model_dump_json()) == base.model_dump(mode='json')
    with pytest.raises(ValidationError):
        restored.terminals[0].traffic_profile.critical_bps = 0
    with pytest.raises(TypeError):
        restored.planning.ahp_pairwise[0][0] = 2
    with pytest.raises(TypeError):
        restored.sites[0] = restored.sites[1]


@pytest.mark.parametrize('axis', ['sites', 'terminals', 'gateways'])
def test_duplicate_ids_rejected_before_world_construction(axis):
    values = scenario_config('tiny').model_dump(mode='json')[axis]
    with pytest.raises(ValueError, match='duplicate'):
        scenario_config('tiny', overrides={axis: values + values[:1]})


@pytest.mark.parametrize('override', [
    {'unknown': 0}, {'planning': {'rng_seed': 1}}, {'duration_s': '600'},
    {'dt_sim': 0}, {'duration_s': 2.25}, {'dt_plan': 1.2}, {'dt_sim': float('nan')},
    {'execution': {'mbb_hit_s': float('inf')}}, {'execution': {'confirm_delay_s': 5.01}},
    {'phase_s': -float('inf')}, {'resources': {'bandwidth_hz': -1}},
    {'seed': 2**32}, {'seed': -1}, {'horizon_steps': True}, {'candidate_limit': 0},
    {'planning': {'model_mbb_overlap': 'false'}}, {'planning': {'ahp_pairwise': [[1]]}},
    {'sites': []}, {'scenario': {'rain_site_id': 'absent', 'rain_attenuation_db': 2}},
    {'scenario': {'gateway_id': 'absent', 'gateway_capacity_bps': 500}},
    {'scenario': {'start_fraction': 0.7}}, {'scenario': {'traffic_multiplier': -0.1}},
])
def test_invalid_configuration_rejected(override):
    with pytest.raises(ValueError):
        load_config(overrides=override)


def test_negative_gateway_capacity_and_dangling_site_are_rejected():
    data = scenario_config('tiny').model_dump(mode='json')
    data['gateways'][0]['capacity_bps'] = -1
    with pytest.raises(ValidationError, match='capacity_bps'):
        ExperimentConfig.model_validate(data)
    data['gateways'][0]['capacity_bps'] = 0
    data['terminals'][0]['site_id'] = 'removed'
    with pytest.raises(ValidationError, match='site_id'):
        ExperimentConfig.model_validate(data)


def test_fractional_confirmation_and_decimal_time_grid():
    cfg = scenario_config('tiny', overrides={
        'dt_sim': 0.1, 'dt_plan': 0.3, 'duration_s': 0.9,
        'execution': {'confirm_delay_s': 0.25},
    })
    assert cfg.execution.confirm_delay_s == 0.25
    with pytest.raises(ValueError, match='integer multiple'):
        load_config(overrides={'dt_sim': 0.1, 'duration_s': 0.300000000000001})


def test_external_overlay_resolves_manifest_at_source(tmp_path, monkeypatch):
    custom = tmp_path / 'experiment' / 'case.yaml'
    custom.parent.mkdir()
    custom.write_text('scenario_id: tiny\nphase_s: -600\nconstellation:\n  dataset_path: inputs/manifest.json\n')
    monkeypatch.chdir(tmp_path)
    cfg = load_config(custom, {'seed': 91})
    assert (cfg.scenario_id, len(cfg.terminals), cfg.seed, cfg.phase_s) == ('tiny', 2, 91, -600)
    assert cfg.constellation.dataset_path == custom.parent / 'inputs' / 'manifest.json'
    assert Path(cfg.model_dump(mode='json')['constellation']['dataset_path']).is_absolute()
    assert load_config().constellation.dataset_path is None


def test_external_duplicate_keys_do_not_silently_override(tmp_path):
    path = tmp_path / 'ambiguous.yaml'
    path.write_text('resources:\n  bandwidth_hz: 1\n  bandwidth_hz: 2\n')
    with pytest.raises(ValueError, match='duplicate YAML key'):
        load_config(path)


@pytest.mark.parametrize('count', [0, -1, True, 1.5])
def test_invalid_count_rejected(count):
    with pytest.raises(ValueError, match='terminal_count'):
        scenario_config('hotspot', terminal_count=count)


def test_catalog_rejects_unknown_or_conflicting_ids():
    with pytest.raises(ValueError, match='unknown scenario_id'):
        scenario_config('../base')
    with pytest.raises(ValueError, match='conflicts'):
        scenario_config('rain', overrides={'scenario_id': 'nominal'})
