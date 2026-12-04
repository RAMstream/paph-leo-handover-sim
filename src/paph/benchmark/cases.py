"""Prepare one exogenous instance, run independent selectors, then publish one group."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import logging
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from paph.config import ExperimentConfig
from paph.environment.scenario import build_world
from paph.io import file_hash, publication, read_json
from paph.planning.calibration import load_calibration
from paph.policies.base import POLICY_IDS, build_selector
from paph.simulation.artifacts import finish_run, start_run, write_policy
from paph.simulation.engine import SimulationCancelled, run_simulation
from paph.simulation.types import RunProgress


@dataclass(frozen=True, slots=True)
class CaseProgress:
    completed_policies: int
    total_policies: int
    policy_id: str
    tick: int
    total_ticks: int


def execute_case(cfg: ExperimentConfig, policy_ids: Sequence[str], output: Path, *, calibration: Path | None = None,
                 policy_configs: dict[str, ExperimentConfig] | None = None, case_id: str | None = None,
                 run_id: str | None = None, progress: Callable[[CaseProgress], None] | None = None,
                 cancelled: Callable[[], bool] | None = None, cache_dir: Path | None = None,
                 shared_calibration: bool = False) -> dict:
    if not policy_ids or len(set(policy_ids)) != len(policy_ids) or any(p not in POLICY_IDS for p in policy_ids):
        raise ValueError('Choose one or more distinct registered policy IDs')
    if 'risk_aware_mpc' in policy_ids and calibration is None:
        raise ValueError('risk_aware_mpc requires an explicit matching calibration package')
    policy_configs = dict(policy_configs or {})
    if any(p not in policy_ids for p in policy_configs):
        raise ValueError('Parameter overrides refer to an unselected policy')
    # Only planner parameters may vary inside a selection comparison. BBM/MBB experiments
    # are separate run groups and therefore retain one shared executor configuration here.
    changing = {'horizon_steps', 'candidate_limit', 'planning'}
    fixed = cfg.model_dump(exclude=changing)
    for policy_cfg in policy_configs.values():
        if fixed != policy_cfg.model_dump(exclude=changing):
            raise ValueError('Policy configurations disagree on the shared physical case')
    max_h = max([cfg.horizon_steps, *(c.horizon_steps for c in policy_configs.values())])
    world_cfg = cfg if max_h == cfg.horizon_steps else cfg.model_copy(update={'horizon_steps': max_h})
    run_id = run_id or str(uuid4())
    case_id = case_id or f'{cfg.scenario_id}-{cfg.seed}'
    start = perf_counter()
    with publication(Path(output)) as stage:
        if cancelled is not None and cancelled():
            raise SimulationCancelled
        world = build_world(world_cfg, cache_dir=cache_dir)
        if calibration is not None:
            calibration = Path(calibration).resolve()
            meta = read_json(calibration / 'manifest.json')
            expected = meta['calibration_hash']
            if (meta['dataset_id'] != cfg.orbit_dataset_id or not isinstance(expected, str) or
                meta.get('selection_hash') != file_hash(calibration / 'selection.json')):
                raise ValueError('Calibration selection or dataset fingerprint mismatch')
            world = replace(world, calibration=load_calibration(calibration, world.geometry, cfg, expected_hash=expected))
        manifest = start_run(stage, cfg, world, list(policy_ids), run_id=run_id, case_id=case_id,
                             calibration=calibration, policy_configs=policy_configs, shared_calibration=shared_calibration)
        for index, policy_id in enumerate(policy_ids):
            effective = policy_configs.get(policy_id, cfg)
            selector = build_selector(policy_id, effective.selector_config())

            def report(p: RunProgress) -> None:
                progress(CaseProgress(index, len(policy_ids), policy_id, p.tick, p.total_ticks))

            try:
                result = run_simulation(selector, world, effective, progress=report if progress is not None else None,
                                        cancelled=cancelled)
            except SimulationCancelled:
                raise
            except Exception as error:
                logging.getLogger(__name__).exception('policy_failed case=%s policy=%s', case_id, policy_id)
                manifest['policies'][policy_id] = {'status': 'failed', 'error': type(error).__name__}
            else:
                write_policy(stage, manifest, policy_id, result)
            if progress is not None:
                steps = round(cfg.duration_s / cfg.dt_sim)
                progress(CaseProgress(index + 1, len(policy_ids), policy_id, steps, steps))
        if cancelled is not None and cancelled():
            raise SimulationCancelled
        manifest['wall_time_s'] = perf_counter() - start
        finish_run(stage, manifest)
    return manifest
