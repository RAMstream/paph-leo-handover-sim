"""HTTP boundary against the actual spawned executor, disk manifest index and numeric trace."""
from importlib.resources import files
from io import BytesIO
import json
from pathlib import Path
import time
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from paph.api.app import create_app
from paph.benchmark.cases import execute_case
from paph.config import scenario_config
from paph.simulation.artifacts import verify

PREFIX = '/api/v1'
FIXTURE = Path(str(files('paph').joinpath('resources', 'fixtures', 'calibration')))
REQUEST = dict(scenario_id='tiny', policy_ids=['strongest_signal', 'risk_aware_mpc'], seed=1, duration_s=20,
               terminal_count=2, orbit_dataset_id='fixture', horizon_steps=2, candidate_limit=2)


@pytest.fixture()
def service(tmp_path):
    app = create_app(tmp_path / 'store', calibrations=(FIXTURE,))
    with TestClient(app, base_url='http://127.0.0.1') as http:
        yield http, tmp_path / 'store'


def test_submit_trace_failure_at_absolute_time_and_complete_export(service, tmp_path):
    http, root = service
    assert http.get(PREFIX + '/health').json()['runner'] == 'ready'
    catalog = http.get(PREFIX + '/catalog').json()
    assert {d['id']: d['calibration'] is not None for d in catalog['datasets']} == {'synthetic': False, 'fixture': True}
    response = http.post(PREFIX + '/runs', json=REQUEST)
    assert response.status_code == 202, response.text
    data = response.json()
    assert data['status'] == 'queued'
    route = PREFIX + '/runs/' + data['run_id']
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        current = http.get(route).json()
        if current['status'] not in ('queued', 'running'):
            break
        time.sleep(.02)
    assert current['status'] == 'succeeded', current
    assert current['progress']['completed_policies'] == 2 and current['wall_time_s'] > 0
    assert http.post(route + '/cancel').json()['status'] == 'succeeded'
    summary = http.get(route + '/summary').json()
    metrics = summary['policies']['strongest_signal']['metrics']
    assert metrics['confirmation_failure_count'] > 0 and metrics['constraint_violation_count'] == 0
    p = {'policy_id': 'strongest_signal', 'terminal_id': 'UE-001'}
    ev = http.get(route + '/events', params={**p, 'type': 'confirm_failed', 'limit': 1}).json()['items'][0]
    assert (ev['time_s'], ev['ue_id'], ev['reason']) == (.5, 'UE-001', 'capacity')
    trace = http.get(route + '/trace', params={**p, 'at_s': ev['time_s'], 'max_points': 2}).json()
    assert len(trace['buckets']) <= 2 and any(b['markers'].get('confirm_failed') for b in trace['buckets'])
    state = trace['frame']['terminals']
    assert len(state) == 1 and state[0]['id'] == 'UE-001' and state[0]['active'] is None
    assert state[0]['pending']['gateway_id'] == 'GW-East' and state[0]['confirm_at_s'] == 1.0
    assert next(g for g in trace['frame']['gateways'] if g['id'] == 'GW-North')['budget_bits'] == 0
    for endpoint, args in [('trace', {**p, 'max_points': 2001}), ('events', {**p, 'limit': 501}),
                           ('trace', {**p, 'at_s': 'NaN'}), ('events', {})]:
        assert http.get(route + '/' + endpoint, params=args).status_code == 422
    assert http.get(route + '/artifacts/not_registered').status_code == 404
    config = http.get(route + '/artifacts/config').json()
    assert config['planning']['budget_mode'] == 'interactive'
    export = http.get(route + '/artifacts/bundle')
    assert export.status_code == 200 and 'attachment' in export.headers['content-disposition']
    unpacked = tmp_path / 'unpacked'
    with ZipFile(BytesIO(export.content)) as z:
        assert 'manifest.json' in z.namelist() and not any(n.startswith('.') for n in z.namelist())
        z.extractall(unpacked)
    assert verify(unpacked)['policy_count'] == 2
    with pytest.raises(ValueError, match='interactive'):
        verify(unpacked, rerun=True)
    assert str(root) not in json.dumps([data, current, config, summary])


def test_validation_origin_and_unknown_results_never_create_jobs(service):
    http, _ = service
    route = PREFIX + '/runs'
    for bad in ({'seed': -1}, {'seed': 2**32}, {'seed': True}, {'duration_s': 9}, {'duration_s': 10.25},
                {'terminal_count': 65}, {'horizon_steps': 19}, {'candidate_limit': 0}, {'policy_ids': []},
                {'policy_ids': ['strongest_signal'] * 2}, {'policy_ids': ['not_registered']}, {'config': 'local'},
                {'scenario_id': 'elsewhere'}, {'orbit_dataset_id': 'unregistered'}, {'orbit_dataset_id': 'synthetic'},
                {'scenario_id': 'nominal', 'orbit_dataset_id': 'synthetic'}):
        response = http.post(route, json={**REQUEST, **bad})
        assert response.status_code == 422, bad
        assert response.json()['error']['details']
    for value in ('NaN', 'Infinity', '1e9999'):
        payload = json.dumps({**REQUEST, 'duration_s': 'NONFINITE'}).replace('"NONFINITE"', value)
        response = http.post(route, content=payload, headers={'Content-Type': 'application/json'})
        assert response.status_code == 422 and 'error' in response.json()
    assert http.post(route, json=REQUEST, headers={'Origin': 'https://unregistered.example'}).status_code == 403
    assert http.get(PREFIX + '/health', headers={'Host': 'unknown.example'}).status_code == 400
    response = http.options(route, headers={'Origin': 'http://localhost:5173', 'Access-Control-Request-Method': 'POST'})
    assert response.headers['access-control-allow-origin'] == 'http://localhost:5173'
    assert http.get(route).json()['items'] == []
    for path in ('/unknown', '/unknown/summary', '/unknown/artifacts/config'):
        response = http.get(route + path)
        assert response.status_code == 404 and 'error' in response.json()
    assert http.post(route + '/unknown/cancel').status_code == 404
    assert http.get(route, params={'cursor': 'not-a-cursor'}).status_code == 422


def test_incremental_cli_discovery_and_keyset_paging(service):
    http, root = service
    path = PREFIX + '/runs'
    assert http.get(path).json()['items'] == []
    ids = set()
    for seed in (9, 10):
        cfg = scenario_config('tiny', terminal_count=1, overrides={'duration_s': 1., 'seed': seed})
        result = execute_case(cfg, ['strongest_signal'], root / 'runs' / f'cli-{seed}')
        ids.add(result['run_id'])
    first = http.get(path, params={'limit': 1}).json()
    second = http.get(path, params={'limit': 1, 'cursor': first['next_cursor']}).json()
    assert {first['items'][0]['run_id'], second['items'][0]['run_id']} == ids
    assert second['next_cursor'] is None
    assert http.get(PREFIX + '/benchmarks', params={'cursor': first['next_cursor']}).status_code == 422
    assert http.post(path + '/' + next(iter(ids)) + '/cancel').json()['status'] == 'succeeded'
