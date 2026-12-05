"""Read the endpoint pairs, matrix cells and joint coordinates in the print plates."""
import numpy as np
from matplotlib.collections import QuadMesh

from paph.materials._report_figures import _paired_plot
from paph.policies.base import POLICIES


_RISK = 'risk_aware_mpc'
_METRICS = ('p10_satisfaction', 'critical_loss')
_VARIANTS = ('risk_quantile_0.5', 'fairness_disabled', 'mbb_overlap_disabled')
_VARIANT_LABELS = ['预算分位改为 0.5', '关闭公平目标与欠账补偿', '规划忽略 MBB 准备预留']


def _stat(pair, metric, mean, ci, seeds, expected):
    v, p, bv, bp = pair
    return dict(scope='overall', scenario_id=None, variant=v, policy_id=p, baseline_variant=bv,
                baseline_id=bp, metric=metric, absolute_diff=mean, absolute_ci=ci,
                matched_seeds=seeds, n=len(seeds), expected_n=expected)


def _case(variant, policy, scene, seed, p10, loss, status='succeeded'):
    return dict(variant=variant, policy_id=policy, scenario_id=scene, seed=seed,
                p10_satisfaction=p10, critical_loss=loss, status=status)


def _marks(ax):
    return [line for line in ax.lines if line.get_marker() not in (None, 'None', '')]


def _row_texts(ax, label):
    y = next(t.get_position()[1] for t in ax.texts if t.get_text() == label)
    return [t.get_text() for t in sorted(ax.texts, key=lambda t: t.get_position()[0])
            if t.get_position()[1] == y]


def test_frozen_slope_connects_each_seeds_own_complete_arm_means():
    base = 'paph_independent'
    pair = ('main', _RISK, 'main', base)
    rows = []
    for seed, bp, rp, bl, rl in [
        (11, (.1, .5), (.4, .6), (.02, .06), (.03, .09)),
        (22, (.8, .6), (.1, .3), (.04, .06), (None, .06)),
        (33, (.1, .3), (None, .5), (.05, .07), (.02, .04)),
    ]:
        for j, scene in enumerate(('rain', 'hotspot')):
            rows.extend([_case('main', base, scene, seed, bp[j], bl[j]),
                         _case('main', _RISK, scene, seed, rp[j], rl[j]),
                         _case('main', 'weighted_myopic', scene, seed, 1., 1.)])
    statistics = [_stat(pair, _METRICS[0], -.15, (-.5, .2), [11, 22], 3),
                  _stat(pair, _METRICS[1], -.005, (-.03, .02), [11, 33], 3)]
    # Scenario / reverse / cross-variant rows must not select different seeds or overwrite the key.
    statistics.extend([dict(statistics[0], scope='scenario', scenario_id='rain', matched_seeds=[33]),
                       dict(statistics[0], baseline_variant='execution_bbm', matched_seeds=[33]),
                       dict(statistics[1], policy_id=base, baseline_id=_RISK, matched_seeds=[22])])
    left, right, key = _paired_plot({'rows': rows[::-1], 'statistics': statistics},
                                   comparison='main', strongest_baseline=base).axes
    for ax, expected in [(left, [(30, 50), (70, 20)]), (right, [(4, 6), (6, 3)])]:
        lines = _marks(ax)
        np.testing.assert_allclose(sorted(tuple(m.get_ydata()) for m in lines), expected)
        for line in lines:
            np.testing.assert_array_equal(line.get_xdata(), [0, 1])
        assert [t.get_text() for t in ax.get_xticklabels()] == ['冻结基线\n独立滚动规划', '风险策略']
        assert '%' in ax.get_title(loc='left')
    assert _row_texts(key, '独立滚动规划（冻结）') == [
        '独立滚动规划（冻结）', '−15  [−50, +20]', '2/3', '−0.5  [−3, +2]', '2/3']


def test_five_baseline_key_keeps_worse_effect_zero_and_partial_intervals():
    stats = []
    for i, p in enumerate(p for p in POLICIES if p.id != _RISK):
        pair = ('main', _RISK, 'main', p.id)
        stats.extend([_stat(pair, _METRICS[0], -i / 100, (-.08, 0.), [11, 12], 3),
                      _stat(pair, _METRICS[1], i / 100, (None, .12), [12], 4)])
    stats[-2].update(absolute_diff=float('nan'), absolute_ci=(-.08, None))
    left, right, key = _paired_plot({'statistics': stats}, comparison='main',
                                   strongest_baseline='max_visible').axes
    # Published effects alone cannot be inverted to manufacture either arm.
    assert not _marks(left) and not _marks(right)
    for i, p in enumerate(p for p in POLICIES if p.id != _RISK):
        label = p.label + ('（冻结）' if p.id == 'max_visible' else '')
        mean = f'−{i}' if i else '0'
        assert _row_texts(key, label) == [
            label, '未定义  [−8, 未定义]' if i == 4 else f'{mean}  [−8, 0]', '2/3',
            ('0' if not i else f'+{i}') + '  [未定义, +12]', '1/4']


def test_mechanism_cells_are_signed_within_seed_contrasts_not_overall_estimates():
    seeds = [11, 14, 17, 20, 23]
    rows, stats = [], []
    p10 = np.array([[2, 0, 1, -3, -2], [0, -2, 4, 6, -8], [-7, 7, 0, 1, -1]], dtype=float)
    loss = -p10 * .125
    for k, seed in enumerate(seeds):
        for j, scene in enumerate(('rain', 'hotspot')):
            # Different scene levels and unequal arm effects make looking at one scene wrong.
            r, l = (.25, .05) if j == 0 else (.75, .10)
            rows.append(_case('reference', _RISK, scene, seed, r, l))
            for i, variant in enumerate(_VARIANTS):
                p_shift = p10[i, k] / 100 * (1.5 if j == 0 else .5)
                l_shift = loss[i, k] / 100 * (.5 if j == 0 else 1.5)
                rows.append(_case(variant, _RISK, scene, seed, r + p_shift, l + l_shift))
    for variant in _VARIANTS:
        for metric in _METRICS:
            stats.append(_stat((variant, _RISK, 'reference', _RISK), metric, .99, None, seeds, 5))
    # One metric is unmatched, one observation is absent, and a third policy-run failed.
    stats[1] = dict(stats[1], matched_seeds=seeds[:-1], n=4)
    rows = [r for r in rows if (r['variant'], r['seed'], r['scenario_id']) != (_VARIANTS[1], 11, 'rain')]
    next(r for r in rows if (r['variant'], r['seed'], r['scenario_id']) ==
         (_VARIANTS[2], 14, 'rain'))['status'] = 'failed'
    rows.append(_case('execution_mbb', _RISK, 'hotspot', 999, 1., 0.))
    stats.extend([dict(stats[0], variant='reference', baseline_variant=_VARIANTS[0], matched_seeds=[999]),
                  dict(stats[0], baseline_id='max_visible', matched_seeds=[999]),
                  dict(stats[0], scope='scenario', matched_seeds=[])])
    left, right = _paired_plot({'rows': rows[::-1], 'statistics': stats}, comparison='mechanism').axes
    loss[0, -1] = np.nan
    for ax, expected in ((left, p10), (right, loss)):
        expected[1, 0] = expected[2, 1] = np.nan
        assert [t.get_text() for t in ax.get_yticklabels()] == _VARIANT_LABELS
        assert [t.get_text() for t in ax.get_xticklabels()] == list(map(str, seeds))
        mesh, = [c for c in ax.collections if isinstance(c, QuadMesh)]
        actual = mesh.get_array().reshape(3, 5).filled(np.nan)
        np.testing.assert_allclose(actual, expected, atol=1e-12, equal_nan=True)
        texts = {t.get_position(): t.get_text() for t in ax.texts}
        for (j, k), value in np.ndenumerate(expected):
            s = texts[k, j]
            if np.isnan(value):
                assert s == '未定义'
            elif value == 0:
                assert s == '0'
            else:
                assert s.startswith('+' if value > 0 else '−')
                np.testing.assert_allclose(float(s.replace('−', '-')), value)
        assert not np.array_equal(mesh.cmap(mesh.norm(0.)), mesh.cmap.get_bad())


def test_execution_plane_uses_both_registered_overall_effects_for_each_selector():
    stats, expected = [], []
    for i, p in enumerate(POLICIES):
        pair = ('execution_mbb', p.id, 'execution_bbm', p.id)
        x, y = i - 2, .2 - i * .1
        expected.append((x, y))
        for metric, val in zip(_METRICS, (x, y), strict=True):
            stats.append(_stat(pair, metric, val / 100, (-.8, .9), [1, 2, 3], 3))
    stats.extend([dict(stats[0], variant='execution_bbm', baseline_variant='execution_mbb', absolute_diff=.99),
                  dict(stats[-1], baseline_id='weighted_myopic', absolute_diff=.99),
                  dict(stats[-1], scope='scenario', scenario_id='hotspot', absolute_diff=.99)])
    plane, key = _paired_plot({'statistics': stats}, comparison='execution').axes
    np.testing.assert_allclose([m.get_xydata()[0] for m in _marks(plane)], expected)
    assert not plane.patches and not plane.collections  # No joint region or synthesized samples.
    for axis, limits in [('x', plane.get_xlim()), ('y', plane.get_ylim())]:
        assert limits[0] < 0 < limits[1]
        assert any(np.all(getattr(line, f'get_{axis}data')() == np.zeros(2)) for line in plane.lines
                   if line.get_linestyle() == '--')
    assert 'p10' in plane.get_xlabel() and '关键损失' in plane.get_ylabel()
    assert all('百分点' in label for label in [plane.get_xlabel(), plane.get_ylabel()])
    assert [t.get_text() for t in key.texts if '　' in t.get_text() and t.get_text()[0].isdigit()] == [
        f'{i}　{p.label}' for i, p in enumerate(POLICIES, 1)]


def test_execution_plane_does_not_move_a_partial_coordinate_onto_an_axis():
    pair = ('execution_mbb', _RISK, 'execution_bbm', _RISK)
    base = ('execution_mbb', 'max_visible', 'execution_bbm', 'max_visible')
    stats = [_stat(pair, _METRICS[0], float('-inf'), (-.01, .02), [1], 3),
             _stat(pair, _METRICS[1], -.002, None, [2, 3], 3),
             _stat(base, _METRICS[0], 0., None, [1], 3),
             _stat(base, _METRICS[1], 0., (0., 0.), [1], 3)]
    plane, key = _paired_plot({'statistics': stats}, comparison='execution').axes
    np.testing.assert_array_equal([line.get_xydata()[0] for line in _marks(plane)], [(0., 0.)])
    assert '(未定义, −0.2)' in [t.get_text() for t in key.texts]
    empty = _paired_plot({'statistics': stats}, comparison='mechanism')
    assert all(not ax.collections and not _marks(ax) for ax in empty.axes)
