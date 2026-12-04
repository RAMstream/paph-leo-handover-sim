"""Manuscript plates from frozen, matched case rows and published overall contrasts."""
from __future__ import annotations

from collections import defaultdict
from math import fsum, isfinite
from typing import Literal

import numpy as np
from matplotlib import rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator

from paph.policies.base import POLICIES


_FIGURE_CM = 16.4
_INK = '#161616'
_SECONDARY = '#525252'
_RULE = '#8d8d8d'
_BLUE = '#0f62fe'
# Adapted from SciencePlots 2.2.2 (Copyright (c) 2018 John Garrett, MIT).
# Carbon type hierarchy and a single print accent; source/rights: references/report-edition.md.
_PLOT_STYLE = {
    'font.family': ['Noto Sans CJK SC'], 'font.size': 9, 'axes.labelsize': 9,
    'xtick.labelsize': 9, 'ytick.labelsize': 9, 'axes.linewidth': .5,
    'xtick.major.width': .5, 'legend.frameon': False, 'axes.grid': False,
    'figure.facecolor': 'white', 'axes.facecolor': 'white', 'savefig.facecolor': 'white',
    'text.color': _INK, 'axes.labelcolor': _INK, 'xtick.color': _INK, 'ytick.color': _INK,
    'text.usetex': False, 'svg.fonttype': 'none', 'pdf.fonttype': 42,
}
_NAMES = {p.id: p.label for p in POLICIES}
_VARIANTS = {'risk_quantile_0.5': '预算分位改为 0.5', 'fairness_disabled': '关闭公平目标与欠账补偿',
             'mbb_overlap_disabled': '规划忽略 MBB 准备预留'}
_Comparison = Literal['main', 'mechanism', 'execution']
_PAIR_STEMS = {'main': 'paper-paired', 'mechanism': 'ablation-paired', 'execution': 'execution-paired'}
_PAIR_KEY = {
    'main': '每条线连接同一种子的冻结基线与风险策略；各臂先在种子内按场景等权。'
            '下栏列出风险策略减去每个基线的均值差、95% 配对区间及匹配/预期种子数。冻结比较详见表 2。',
    'mechanism': '每格为同一种子两个场景等权后的差值（变体 − 完整，百分点）。'
                 '两指标分别定色阶：负值偏蓝，正值偏橙；灰格为未定义。总体差、95% 配对区间和分母见表 8。',
    'execution': '每点代表一个选择器的两项总体均值差（MBB − BBM，百分点）。'
                 '向右表示满足率提高，向下表示损失减少。表 9 列出各指标的 95% 配对区间和分母。',
}
_RISK = 'risk_aware_mpc'
_METRICS = ('p10_satisfaction', 'critical_loss')


def _figure(height):
    fig = Figure(figsize=(_FIGURE_CM / 2.54, height))
    FigureCanvasAgg(fig)
    return fig


def _finite(value):
    return value is not None and isfinite(value)


def _signed(value):
    """Signed percentage points; never round a small nonzero effect to zero."""
    if not _finite(value):
        return '未定义'
    return format(value, '+.3g').replace('-', '−') if value else '0'


def _pp(value):
    return 100 * value if _finite(value) else None


def _case_arms(summary):
    arms = defaultdict(dict)
    for row in summary.get('rows', ()):
        arm = arms[row['variant'], row['policy_id']]
        key = row['scenario_id'], row['seed']
        if key in arm:
            raise ValueError('Repeated (variant, policy, scenario, seed) case')
        arm[key] = row
    return arms


def _seed_pairs(arms, statistics, pair):
    """Recover both seed-level arms, not endpoints inferred from a contrast mean."""
    a, b = arms.get(pair[:2], {}), arms.get(pair[2:], {})
    keys = a.keys() | b.keys()
    scenes = sorted({scene for scene, _ in keys})
    seeds = {seed for _, seed in keys}
    values = {}
    for metric in _METRICS:
        published = statistics.get((*pair, metric), {})
        for seed in published.get('matched_seeds', ()):
            seeds.add(seed)
            block = [(a.get((s, seed)), b.get((s, seed))) for s in scenes]
            if not block or any(r is None or r['status'] != 'succeeded' or not _finite(r.get(metric))
                                for match in block for r in match):
                continue
            # Same reduction/order as benchmark.statistics._paired_rows: each arm
            # gets its own complete, equal-scene average before taking differences.
            values[metric, seed] = (fsum(ra[metric] for ra, _ in block) / len(block),
                                    fsum(rb[metric] for _, rb in block) / len(block))
    return seeds, values


def _estimate(row):
    if row is None:
        return '未发布', '—'
    ci = row.get('absolute_ci')
    interval = ('未定义' if ci is None else
                '[' + ', '.join(_signed(_pp(v)) for v in ci) + ']')
    return f"{_signed(_pp(row.get('absolute_diff')))}  {interval}", f"{row['n']}/{row['expected_n']}"


def _slopes(summary, statistics, baseline):
    fig = _figure(4.26)
    pair = ('main', _RISK, 'main', baseline)
    _, pairs = _seed_pairs(_case_arms(summary), statistics, pair)
    for i, (metric, title) in enumerate(zip(_METRICS, ('终端满足率 p10（%）', '关键损失（%）'), strict=True)):
        ax = fig.add_axes((.088 + .495 * i, .535, .355, .368))
        ax.set_title(f"{'ab'[i]}　{title}", loc='left', fontsize=10, fontweight='bold')
        frozen = '冻结基线' + (f'\n{_NAMES[baseline]}' if baseline in _NAMES else '')
        ax.set_xticks([0, 1], [frozen, '风险策略'])
        ax.get_xticklabels()[1].set_color(_BLUE)
        ax.set_xlim(-.26, 1.26)
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.spines[['top', 'right']].set_visible(False)
        ax.tick_params(length=3)
        for (m, _), (risk, base) in pairs.items():
            if m == metric:
                ax.plot([0, 1], [100 * base, 100 * risk], color=_SECONDARY, linewidth=.7,
                        marker='o', markerfacecolor='white', markeredgewidth=.8, markersize=3.8)
        if not ax.lines:
            ax.set_yticks([])
            ax.text(.5, .5, '无匹配观测', ha='center', va='center', transform=ax.transAxes)

    # Compact numerical key: two independent estimates, intervals and denominators per baseline.
    key = fig.add_axes((.006, .01, .985, .407))
    key.set(xlim=(0, 1), ylim=(0, 1))
    key.set_axis_off()
    key.text(0, .99, 'c　风险策略 − 基线（百分点）', fontsize=10, fontweight='bold', va='top')
    cols = (0, .228, .488, .580, .913)
    for x, title in zip(cols, ('基线选择器', 'Δp10 [95% CI]', 'n/预期', 'Δ关键损失 [95% CI]', 'n/预期'), strict=True):
        key.text(x, .758, title, va='baseline', color=_SECONDARY)
    key.axhline(.715, color=_RULE, linewidth=.6)
    for i, p in enumerate(p for p in POLICIES if p.id != _RISK):
        label = p.label + ('（冻结）' if p.id == baseline else '')
        cells = [label]
        for metric in _METRICS:
            cells.extend(_estimate(statistics.get(('main', _RISK, 'main', p.id, metric))))
        for x, text in zip(cols, cells, strict=True):
            key.text(x, .625 - i * .135, text, va='center',
                     fontweight='bold' if x == 0 and p.id == baseline else 'normal',
                     color=_BLUE if x == 0 and p.id == baseline else _INK)
    return fig


def _matrices(summary, statistics):
    arms = _case_arms(summary)
    seeds, per_variant = set(), []
    for variant in _VARIANTS:
        ids, values = _seed_pairs(arms, statistics, (variant, _RISK, 'reference', _RISK))
        seeds.update(ids)
        per_variant.append(values)
    ordered = sorted(seeds)
    fig = _figure(3.49)
    cmap = LinearSegmentedColormap.from_list('signed-effects', ['#77a7dc', '#ffffff', '#e89a64'],
                                            N=257).with_extremes(bad='#dddddd')
    for i, (metric, title) in enumerate(zip(_METRICS, ('终端满足率 p10', '关键损失'), strict=True)):
        ax = fig.add_axes((.278, .605 - .468 * i, .709, .263))
        ax.set_title(f"{'ab'[i]}　{title}差（百分点）", loc='left', pad=5,
                     fontsize=10, fontweight='bold')
        ax.set_yticks(range(len(_VARIANTS)), list(_VARIANTS.values()))
        ax.set_xticks(range(len(ordered)), [str(s) for s in ordered])
        ax.set_ylim(len(_VARIANTS) - .5, -.5)
        ax.tick_params(length=0)
        ax.spines[:].set_visible(False)
        if not ordered:
            ax.text(.5, .5, '无已发布配对数据', ha='center', va='center', transform=ax.transAxes)
            continue
        cells = np.full((len(_VARIANTS), len(ordered)), np.nan)
        for j, values in enumerate(per_variant):
            for k, seed in enumerate(ordered):
                if (metric, seed) in values:
                    changed, reference = values[metric, seed]
                    cells[j, k] = 100 * (changed - reference)
        valid = cells[np.isfinite(cells)]
        limit = np.max(np.abs(valid), initial=0.) or 1.
        # QuadMesh exports each actual cell as a vector path, including missing cells.
        ax.pcolormesh(np.arange(len(ordered) + 1) - .5, np.arange(len(_VARIANTS) + 1) - .5,
                      cells, cmap=cmap, vmin=-limit, vmax=limit, edgecolors='#bcbcbc', linewidth=.55)
        ax.set_xlim(-.5, len(ordered) - .5)
        for (j, k), value in np.ndenumerate(cells):
            ax.text(k, j, _signed(value), ha='center', va='center')
    fig.text(.633, .004, '外生种子', ha='center', va='bottom')
    return fig


def _effect_plane(statistics):
    fig = _figure(3.35)
    ax = fig.add_axes((.11, .182, .545, .70))
    ax.set_title('a　执行方式：MBB − BBM', loc='left', fontsize=10, fontweight='bold')
    ax.set_xlabel('终端满足率 p10 差（百分点）')
    ax.set_ylabel('关键损失差（百分点）')
    ax.spines[['top', 'right']].set_visible(False)
    ax.axhline(0, linewidth=.65, linestyle='--', color=_RULE, zorder=0)
    ax.axvline(0, linewidth=.65, linestyle='--', color=_RULE, zorder=0)
    for axis in (ax.xaxis, ax.yaxis):
        axis.set_major_locator(MaxNLocator(nbins=4))
        axis.set_major_formatter(FuncFormatter(lambda x, _: _signed(x)))
    ax.margins(x=.14, y=.15)
    key = fig.add_axes((.694, .035, .302, .85))
    key.set_axis_off()
    key.text(0, 1.035, 'b　选择器', fontsize=10, fontweight='bold')
    key.text(0, .95, '坐标（Δp10，Δ损失）', color=_SECONDARY)
    labels = defaultdict(list)
    for index, p in enumerate(POLICIES, 1):
        point = tuple(_pp(statistics.get(('execution_mbb', p.id, 'execution_bbm', p.id, m), {})
                          .get('absolute_diff')) for m in _METRICS)
        y = .839 - (index - 1) * .151
        key.text(0, y, f'{index}　{p.label}')
        key.text(.14, y - .066, f'({_signed(point[0])}, {_signed(point[1])})', color=_SECONDARY)
        if None not in point:
            ax.plot(*point, marker='o', linestyle='none', color=_BLUE, markersize=4.6)
            labels[point].append(str(index))
    for point, indices in labels.items():
        ax.annotate(','.join(indices), point, xytext=(4, 3), textcoords='offset points', fontweight='bold')
    if not labels:
        ax.text(.5, .7, '无完整的双指标配对差', ha='center', va='center', transform=ax.transAxes)
    return fig


def _paired_plot(summary: dict, *, comparison: _Comparison, strongest_baseline: str | None = None) -> Figure:
    statistics = {(r['variant'], r['policy_id'], r['baseline_variant'], r['baseline_id'], r['metric']): r
                  for r in summary['statistics'] if r['scope'] == 'overall' and r['metric'] in _METRICS}
    with rc_context(_PLOT_STYLE):
        if comparison == 'main':
            return _slopes(summary, statistics, strongest_baseline or summary.get('strongest_baseline'))
        if comparison == 'mechanism':
            return _matrices(summary, statistics)
        if comparison == 'execution':
            return _effect_plane(statistics)
        raise ValueError(f'Unknown paired comparison: {comparison}')
