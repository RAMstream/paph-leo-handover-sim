"""Validated experiment inputs and the read-only subset available to selectors."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal, Self, TypeVar

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


def _freeze_sequence(value: object) -> object:
    return tuple(value) if isinstance(value, list) else value


T = TypeVar('T')
SequenceInput = Annotated[tuple[T, ...], BeforeValidator(_freeze_sequence)]
Identifier = Annotated[str, Field(min_length=1, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')]
Positive = Annotated[float, Field(gt=0)]
Nonnegative = Annotated[float, Field(ge=0)]
Proportion = Annotated[float, Field(ge=0, le=1)]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True, allow_inf_nan=False)


class SiteConfig(_Frozen):
    id: Identifier
    lat_deg: Annotated[float, Field(ge=-90, le=90)]
    lon_deg: Annotated[float, Field(ge=-180, le=180)]


class GatewayConfig(SiteConfig):
    capacity_bps: Nonnegative
    base_terrestrial_ms: Nonnegative


class TrafficProfile(_Frozen):
    critical_bps: Nonnegative
    normal_bps: Nonnegative


class TerminalConfig(_Frozen):
    id: Identifier
    site_id: Identifier
    traffic_profile: TrafficProfile


class ResourceConfig(_Frozen):
    bandwidth_hz: Nonnegative
    snr_threshold_db: float
    min_elev_deg: Annotated[float, Field(ge=0, le=90)]


class ConstellationConfig(_Frozen):
    num_planes: Annotated[int, Field(gt=0)]
    sats_per_plane: Annotated[int, Field(gt=0)]
    altitude_km: Positive
    inclination_deg: Annotated[float, Field(ge=0, le=180)]
    dataset_path: Path | None = None

    @field_validator('dataset_path', mode='before')
    @classmethod
    def _parse_path(cls, value: object) -> object:
        if isinstance(value, str):
            if not value.strip():
                raise ValueError('dataset_path cannot be empty')
            return Path(value)
        return value


class ExecutionConfig(_Frozen):
    confirm_delay_s: Nonnegative
    mbb_hit_s: Nonnegative
    bbm_hit_s: Nonnegative
    dwell_s: Nonnegative
    mode: Literal['mbb', 'bbm']


class PlanningConfig(_Frozen):
    risk_quantile: Annotated[float, Field(ge=0.5, le=1)]
    fairness_enabled: bool
    model_mbb_overlap: bool
    budget_mode: Literal['research', 'interactive']
    ahp_pairwise: SequenceInput[SequenceInput[Positive]]

    @field_validator('ahp_pairwise')
    @classmethod
    def _check_ahp(cls, matrix: tuple[tuple[float, ...], ...]) -> tuple[tuple[float, ...], ...]:
        if len(matrix) != 4 or any(len(row) != 4 for row in matrix):
            raise ValueError('ahp_pairwise must be a 4 by 4 matrix (delay, switch, airtime, risk)')
        if any(matrix[i][i] != 1 for i in range(4)):
            raise ValueError('ahp_pairwise diagonal entries must be one')
        return matrix


class ScenarioConfig(_Frozen):
    """Modifiers for the world generator, never supplied to policy implementations."""

    start_fraction: Proportion
    end_fraction: Proportion
    traffic_multiplier: Nonnegative
    rain_site_id: Identifier | None
    rain_attenuation_db: Nonnegative
    gateway_id: Identifier | None
    gateway_capacity_bps: Nonnegative | None
    hotspot_fraction: Proportion

    @model_validator(mode='after')
    def _check_event(self) -> Self:
        if self.start_fraction >= self.end_fraction:
            raise ValueError('scenario window requires start_fraction < end_fraction')
        if self.rain_attenuation_db > 0 and self.rain_site_id is None:
            raise ValueError('positive rain_attenuation_db requires rain_site_id')
        if (self.gateway_id is None) != (self.gateway_capacity_bps is None):
            raise ValueError('gateway_id and gateway_capacity_bps must be set together')
        return self


def _order_entities(values: tuple[T, ...]) -> tuple[T, ...]:
    if not values:
        raise ValueError('at least one entity is required')
    ordered = tuple(sorted(values, key=lambda entity: entity.id))
    if any(left.id == right.id for left, right in zip(ordered, ordered[1:])):
        raise ValueError('duplicate entity ID')
    return ordered


class _ControlParameters(_Frozen):
    duration_s: Positive
    dt_sim: Positive
    dt_plan: Positive
    horizon_steps: Annotated[int, Field(gt=0)]
    candidate_limit: Annotated[int, Field(gt=0)]
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)]
    orbit_dataset_id: Identifier
    sites: Annotated[SequenceInput[SiteConfig], AfterValidator(_order_entities)]
    terminals: Annotated[SequenceInput[TerminalConfig], AfterValidator(_order_entities)]
    gateways: Annotated[SequenceInput[GatewayConfig], AfterValidator(_order_entities)]
    resources: ResourceConfig
    execution: ExecutionConfig
    planning: PlanningConfig

    @model_validator(mode='after')
    def _check_control_parameters(self) -> Self:
        # Interpret the supplied decimal seconds, not the inexact binary float ratio.
        step = Fraction(str(self.dt_sim))
        for name in ('duration_s', 'dt_plan'):
            if (Fraction(str(getattr(self, name))) / step).denominator != 1:
                raise ValueError(f'{name} must be an integer multiple of dt_sim')
        if self.execution.confirm_delay_s > self.dt_plan:
            raise ValueError('confirm_delay_s cannot exceed dt_plan')
        site_ids = {site.id for site in self.sites}
        for terminal in self.terminals:
            if terminal.site_id not in site_ids:
                raise ValueError(f'unknown site_id {terminal.site_id!r} on terminal {terminal.id!r}')
        return self


class SelectorConfig(_ControlParameters):
    """Static public inputs. There is no reference back to the world configuration."""


class ExperimentConfig(_ControlParameters):
    phase_s: float
    scenario_id: Identifier
    constellation: ConstellationConfig
    scenario: ScenarioConfig

    @model_validator(mode='after')
    def _check_targets(self) -> Self:
        if self.scenario.rain_site_id is not None and not any(
            s.id == self.scenario.rain_site_id for s in self.sites
        ):
            raise ValueError('scenario.rain_site_id does not identify a configured site')
        if self.scenario.gateway_id is not None and not any(
            g.id == self.scenario.gateway_id for g in self.gateways
        ):
            raise ValueError('scenario.gateway_id does not identify a configured gateway')
        return self

    def selector_config(self) -> SelectorConfig:
        return SelectorConfig.model_construct(**{
            name: getattr(self, name) for name in SelectorConfig.model_fields
        })


class _ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        keys = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ValueError('configuration keys must be strings')
            if key in keys:
                raise ValueError(f'duplicate YAML key {key!r}')
            keys.add(key)
        return super().construct_mapping(node, deep=deep)


def _read_yaml(source) -> dict[str, object]:
    with source.open('r', encoding='utf-8') as stream:
        value = yaml.load(stream, Loader=_ConfigLoader)
    if not isinstance(value, dict):
        raise ValueError('configuration must be a YAML mapping')
    return value


_CONFIGS = files('paph').joinpath('resources', 'configs')


@lru_cache(maxsize=1)
def scenario_ids() -> tuple[str, ...]:
    """Return the stable IDs of the scenarios shipped in this package."""
    return tuple(sorted(
        entry.name.removesuffix('.yaml') for entry in _CONFIGS.joinpath('scenarios').iterdir()
        if entry.is_file() and entry.name.endswith('.yaml')
    ))


@lru_cache(maxsize=1)
def _base() -> dict[str, object]:
    return _read_yaml(_CONFIGS.joinpath('base.yaml'))


@lru_cache(maxsize=None)
def _catalog(scenario_id: str) -> dict[str, object]:
    if scenario_id not in scenario_ids():
        raise ValueError(f'unknown scenario_id: {scenario_id!r}')
    return _read_yaml(_CONFIGS.joinpath('scenarios', scenario_id + '.yaml'))


def _merge(left: dict, right: Mapping) -> dict:
    """Maps overlay recursively. Sequences replace the entire identity axis."""
    result = left.copy()
    for key, value in right.items():
        existing = result.get(key)
        result[key] = _merge(existing, value) if isinstance(existing, dict) and isinstance(value, Mapping) else value
    return result


def _make_config(
    requested_id: str | None, terminal_count: int | None, path: Path | None, overrides: dict[str, object] | None
) -> ExperimentConfig:
    external = _read_yaml(path) if path is not None else {}
    overlay = _merge(external, overrides or {})
    scenario_id = overlay.get('scenario_id', _base()['scenario_id']) if requested_id is None else requested_id
    if not isinstance(scenario_id, str):
        raise ValueError('scenario_id must be a string')
    if requested_id is not None and overlay.get('scenario_id', requested_id) != requested_id:
        raise ValueError('explicit scenario_id conflicts with configuration')
    if terminal_count is not None and (type(terminal_count) is not int or terminal_count < 1):
        raise ValueError('terminal_count must be a positive integer')

    data = _merge(_merge(_base(), _catalog(scenario_id)), overlay)
    data['scenario_id'] = scenario_id
    # Validate the modifiers before using a numeric fraction to distribute generated UEs.
    modifiers = ScenarioConfig.model_validate(data['scenario'])
    if 'terminals' in overlay:
        if terminal_count is not None and isinstance(data['terminals'], (list, tuple)) and len(data['terminals']) != terminal_count:
            raise ValueError('terminal_count conflicts with explicit terminal list')
    elif terminal_count is not None or modifiers.hotspot_fraction:
        sites = _order_entities(tuple(SiteConfig.model_validate(s) for s in data['sites']))
        count = len(data['terminals']) if terminal_count is None else terminal_count
        pool = [s.id for s in sites]
        concentrated = int(count * modifiers.hotspot_fraction + 0.5)
        others = (pool[1:] or pool) if modifiers.hotspot_fraction else pool
        profile = data['terminals'][0]['traffic_profile']
        data['terminals'] = [
            {'id': f'UE-{i+1:03d}', 'site_id': pool[0] if i < concentrated else others[(i-concentrated) % len(others)],
             'traffic_profile': profile} for i in range(count)
        ]
    constellation = data['constellation']
    if isinstance(constellation, dict) and constellation.get('dataset_path') is not None:
        raw = constellation['dataset_path']
        if isinstance(raw, (str, Path)) and str(raw).strip():
            location = Path(raw).expanduser()
            if not location.is_absolute() and path is not None:
                location = path.parent / location
            data['constellation'] = {**constellation, 'dataset_path': location.resolve()}
    return ExperimentConfig.model_validate(data)


def load_config(path: Path | None = None, overrides: dict[str, object] | None = None) -> ExperimentConfig:
    """Apply base → selected catalog → external YAML → in-memory overrides."""
    return _make_config(None, None, path, overrides)


def scenario_config(
    scenario_id: str, *, terminal_count: int | None = None,
    overrides: dict[str, object] | None = None, path: Path | None = None,
) -> ExperimentConfig:
    """Resolve a catalog entry, optionally generating a new population at its sites."""
    if not isinstance(scenario_id, str):
        raise ValueError('scenario_id must be a string')
    return _make_config(scenario_id, terminal_count, path, overrides)
