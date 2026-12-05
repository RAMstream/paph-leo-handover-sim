"""Catalog-backed HTTP inputs. The client can select IDs, never paths or arbitrary config."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from paph.api.errors import ApiError
from paph.benchmark.calibrate import checked_bundle
from paph.config import ExperimentConfig, load_config, scenario_config, scenario_ids
from paph.environment.tle import load_dataset
from paph.io import file_hash, member, read_json
from paph.policies.base import POLICIES, POLICY_IDS


LIMITS = {'duration_s': (10, 900), 'terminal_count': (1, 64), 'horizon_steps': (1, 18),
          'candidate_limit': (1, 10), 'seed': (0, 2**32 - 1)}
_NAMES = {'nominal': ('均匀轻载', '终端轮流分布在四个站点'),
          'hotspot': ('站点热点', '75% 的终端位于首站'),
          'congestion': ('业务拥塞', '中间 20% 的模拟时段需求加倍'),
          'rain': ('共同雨衰', '中间 20% 的模拟时段首站额外衰减 8 dB'),
          'gateway': ('馈电限容', '中间 20% 的模拟时段北网关容量降至 5 Mbit/s'),
          'tiny': ('双站验证场景', '两颗测试星；含共享容量竞争、确认失败和几何失联')}
# Display metadata: Apache ECharts 6.1.0, theme/dark.js, first six category colors.
_COLORS = ('#4992ff', '#7cffb2', '#fddd60', '#ff6e76', '#58d9f9', '#05c091')


def invalid(field: str, message: str) -> ApiError:
    return ApiError(422, 'invalid_request', message, [{'field': field, 'message': message}])


class RunRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)

    scenario_id: Annotated[str, Field(min_length=1, max_length=80)]
    policy_ids: Annotated[list[Annotated[str, Field(max_length=80)]], Field(min_length=1, max_length=len(POLICIES))]
    seed: Annotated[int, Field(ge=LIMITS['seed'][0], le=LIMITS['seed'][1])]
    duration_s: Annotated[float, Field(ge=LIMITS['duration_s'][0], le=LIMITS['duration_s'][1])]
    terminal_count: Annotated[int, Field(ge=LIMITS['terminal_count'][0], le=LIMITS['terminal_count'][1])]
    orbit_dataset_id: Annotated[str, Field(min_length=1, max_length=80)]
    horizon_steps: Annotated[int, Field(ge=LIMITS['horizon_steps'][0], le=LIMITS['horizon_steps'][1])]
    candidate_limit: Annotated[int, Field(ge=LIMITS['candidate_limit'][0], le=LIMITS['candidate_limit'][1])]

    @field_validator('policy_ids')
    @classmethod
    def distinct_registered(cls, value):
        if set(value) - set(POLICY_IDS) or len(value) != len(set(value)):
            raise ValueError('策略必须来自目录且不得重复')
        return value


class Catalog:
    def __init__(self, dataset_root: Path | None, calibrations: tuple[Path, ...]):
        self.paths: dict[str, Path] = {}
        self.calibrations: dict[str, Path] = {}
        self._masks: dict[str, dict] = {}
        self._quantiles: dict[str, float] = {}
        datasets = {'synthetic': {'label': '合成 Walker 星座', 'kind': 'synthetic'},
                    'fixture': {'label': '双站验证星图', 'kind': 'fixture'}}
        if dataset_root is not None:
            root = Path(dataset_root).resolve()
            for folder in sorted(root.glob('*')):
                if not re.fullmatch(r'[a-f0-9]{16}', folder.name) or folder.is_symlink() or not folder.is_dir():
                    continue
                source = member(folder, 'manifest.json')
                doc, _ = load_dataset(source, folder.name)
                self.paths[folder.name] = source
                self._masks[folder.name] = doc
                datasets[folder.name] = {'label': '固定 TLE · ' + folder.name, 'kind': 'tle',
                                         't0_utc': doc['t0_utc'], 'valid_windows_s': doc['valid_windows_s']}
        for root in calibrations:
            root = Path(root).resolve(strict=True)
            meta = read_json(member(root, 'manifest.json'))
            dataset, purpose = meta.get('dataset_id'), meta.get('purpose')
            if dataset not in datasets or dataset in self.calibrations:
                raise ValueError('Calibration needs a distinct registered dataset')
            allowed = {'synthetic': {'demo', 'research'}, 'fixture': {'smoke'}}.get(dataset, {'tle'})
            if purpose not in allowed:
                raise ValueError('Calibration purpose does not match the orbit dataset')
            meta, selected = checked_bundle(root, dataset_id=dataset, purpose=purpose,
                                            dataset_hash=file_hash(self.paths[dataset]) if dataset in self.paths else None)
            self.calibrations[dataset] = root
            self._quantiles[dataset] = selected['policies']['risk_aware_mpc']['risk_quantile']
            datasets[dataset]['calibration'] = {'purpose': purpose, 'sha256': meta['calibration_hash']}
        self.datasets = datasets
        base = load_config()
        self.document = {
            'scenarios': [{'id': key, 'label': _NAMES[key][0], 'description': _NAMES[key][1]} for key in scenario_ids()],
            'policies': [{'id': p.id, 'label': p.label, 'color': color} for p, color in zip(POLICIES, _COLORS, strict=True)],
            'datasets': [{'id': key, 'calibration': None, **value} for key, value in datasets.items()],
            'limits': LIMITS,
            'defaults': {'scenario_id': 'nominal', 'policy_ids': ['strongest_signal', 'coordinated_nominal',
                         'risk_aware_mpc' if 'synthetic' in self.calibrations else 'weighted_myopic'],
                         'seed': 42, 'duration_s': 60, 'terminal_count': 8, 'orbit_dataset_id': 'synthetic',
                         'horizon_steps': 6, 'candidate_limit': 4},
            'assumptions': {'bandwidth_hz': base.resources.bandwidth_hz,
                            'gateways': [{'id': g.id, 'capacity_bps': g.capacity_bps} for g in base.gateways],
                            'dt_sim': base.dt_sim, 'dt_plan': base.dt_plan, 'confirm_delay_s': base.execution.confirm_delay_s}}

    def resolve(self, body: RunRequest) -> tuple[ExperimentConfig, Path | None]:
        dataset = body.orbit_dataset_id
        if body.scenario_id not in scenario_ids():
            raise invalid('scenario_id', '场景未在目录中注册')
        if dataset not in self.datasets or (body.scenario_id == 'tiny') != (dataset == 'fixture'):
            raise invalid('orbit_dataset_id', '轨道数据未注册或与场景不匹配')
        if 'risk_aware_mpc' in body.policy_ids and dataset not in self.calibrations:
            raise invalid('policy_ids', '风险感知策略需要为此轨道显式注册校准库')
        planning = {'budget_mode': 'interactive'}
        if dataset in self._quantiles:
            planning['risk_quantile'] = self._quantiles[dataset]
        overrides = {**body.model_dump(exclude={'policy_ids', 'scenario_id', 'terminal_count'}), 'planning': planning}
        if dataset in self.paths:
            overrides['constellation'] = {'dataset_path': self.paths[dataset]}
        try:
            cfg = scenario_config(body.scenario_id, terminal_count=body.terminal_count, overrides=overrides)
        except ValidationError as exc:
            raise invalid('duration_s', '模拟时长必须是物理步长的整倍数') from exc
        if dataset in self._masks:
            from paph.environment.orbit import validate_tle_domain
            try:
                validate_tle_domain(cfg, self._masks[dataset])
            except ValueError as exc:
                raise invalid('orbit_dataset_id', '站点、采样网格或包含预测尾部的时间超出冻结范围') from exc
        return cfg, self.calibrations.get(dataset)
