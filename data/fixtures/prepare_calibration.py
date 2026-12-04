"""Rebuild the bundled tiny-world calibration; never use it for research profiles."""
import argparse
from pathlib import Path

from paph.config import scenario_config
from paph.environment.scenario import build_world
from paph.io import file_hash, publication, write_json
from paph.planning.calibration import CalibrationTrace, fit_calibration, fit_priors, save_calibration
from paph.policies.base import POLICY_IDS


def prepare(output: Path) -> None:
    def inputs(seed: int):
        cfg = scenario_config('tiny', overrides={'duration_s': 41.0, 'seed': seed})
        world = build_world(cfg)
        n = round(cfg.duration_s / cfg.dt_sim)
        geo = world.geometry
        trace = CalibrationTrace(geo.full_sat_ids, geo.site_ids, world.background_load[:n], world.site_attenuation_db[:n])
        return cfg, geo, trace

    cfg, geo, prefix = inputs(7)
    _, _, separate = inputs(8)
    priors = fit_priors(geo, cfg, [prefix])
    bundle = fit_calibration(geo, cfg, [separate], priors=priors)
    hk = {'horizon_steps': cfg.horizon_steps, 'candidate_limit': cfg.candidate_limit}
    with publication(output) as stage:
        hashes = save_calibration(bundle, stage)
        selection = {'schema_version': 2, 'purpose': 'smoke', 'strongest_baseline': None,
                     'policies': {policy: {} if i < 3 else hk if i < 5 else {**hk, 'risk_quantile': cfg.planning.risk_quantile}
                                  for i, policy in enumerate(POLICY_IDS)},
                     'provenance': {'rule': 'fixed_fixture', 'prior_seed': 7, 'block_seed': 8, 'duration_s': 41}}
        write_json(stage / 'selection.json', selection)
        selection_hash = file_hash(stage / 'selection.json')
        artifacts = {'selection': {'path': 'selection.json', 'sha256': selection_hash},
                     'predictor': {'path': 'predictor.json', 'sha256': hashes['predictor.json']},
                     'blocks': {'path': 'blocks.npz', 'sha256': hashes['blocks.npz']}}
        write_json(stage / 'manifest.json', {'kind': 'calibration', 'schema_version': 2, 'purpose': 'smoke',
                                             'dataset_id': cfg.orbit_dataset_id, 'status': 'succeeded',
                                             'selection_hash': selection_hash, 'calibration_hash': hashes['predictor.json'],
                                             'artifacts': artifacts})


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    prepare(parser.parse_args().output.resolve())
