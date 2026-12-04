// This view only selects registered rows and converts display units. No estimates are fitted here.
const risk = 'risk_aware_mpc';
const names = {
  strongest_signal: '最高仰角', max_visible: '最长可见', weighted_myopic: '加权即时',
  paph_independent: '独立规划', coordinated_nominal: '点预测协同', risk_aware_mpc: '风险感知协同',
};
export const scenes = {nominal: '均匀轻载', hotspot: '站点热点', congestion: '业务拥塞', rain: '共同雨衰', gateway: '网关限流'};
const decisions = {passed: '通过', failed: '未通过', indeterminate: '不可判定', not_applicable: '不适用'};
const gateSpecs = [
  ['p10_satisfaction', 'p10 下界', 100, '个百分点'], ['critical_loss', '关键损失上界', 100, '个百分点'],
  ['goodput_bps', '吞吐相对下界', 100, '%'], ['p95_one_way_delay_ms', '时延相对上界', 100, '%'],
  ['planning_p95_s', '规划 p95', 1, 's'],
];
export const ablations = {'risk_quantile_0.5': '中位预算', fairness_disabled: '去公平项', mbb_overlap_disabled: '去重叠项'};
export const refIds = ['preho', 'park', 'capacity', 'mcs'];

function unique(items, description, filter) {
  const matches = items.filter(filter);
  if (matches.length !== 1) throw new Error(`Expected one registered ${description}; found ${matches.length}`);
  return matches[0];
}
function finite(x) {
  if (!Number.isFinite(x)) throw new Error(`Not a finite measurement: ${x}`);
  return x;
}
export function num(x) {
  if (x === null) return '无定义';
  const abs = Math.abs(finite(x));
  if (abs > 0 && (abs < 0.001 || abs >= 1e5)) return x.toExponential(2).replace('e+', 'e');
  return String(Number(x.toPrecision(4)));
}
function bounded(row, scale) {
  const ci = row.absolute_ci, point = row.absolute_diff;
  if (ci !== null && (!Array.isArray(ci) || ci.length !== 2 || point === null || finite(ci[1]) < finite(ci[0]))) {
    throw new Error('Malformed absolute confidence interval');
  }
  return {value: point === null ? null : finite(point) * scale,
    ci: ci === null ? null : ci.map(x => finite(x) * scale), n: row.n, expected: row.expected_n,
    failed: row.failed_pairs, undefined: row.undefined_pairs};
}
export function interval(v) {
  return v.ci === null ? '区间无定义' : `[${num(v.ci[0])}, ${num(v.ci[1])}]`;
}
export function estimate(v) { return `${num(v.value)}  ${interval(v)}`; }
function matched(summary, base, metric, variant = 'main', scope = 'overall', scene = null, baseVariant = variant) {
  return unique(summary.statistics, `${summary.profile}/${variant}/${base}/${scope}/${scene}/${metric}`, r =>
    r.scope === scope && r.scenario_id === scene && r.policy_id === risk && r.baseline_id === base &&
    r.variant === variant && r.baseline_variant === baseVariant && r.metric === metric);
}
export function ciPlotData(points) {
  // Zero is an observation. A missing interval is not a zero-width interval.
  return points.filter(p => p.value !== null && p.ci !== null).map(p => {
    const [low, high] = p.ci;
    // A percentile interval need not enclose its point estimate. Keep the visible marker at the
    // estimate and attach the native error bars to an invisible, independently editable anchor.
    const anchor = Math.max(low, Math.min(high, p.value));
    return {label: p.label, value: p.value, low, high, anchor};
  });
}
export function readView(e) {
  if (e.schema_version !== 1) throw new Error('Unsupported materials evidence schema');
  const {paper, ablation, tle, scaling} = e.profiles;
  const baseline = e.selection.strongest_baseline;
  if (!Object.hasOwn(names, baseline) || baseline === risk || baseline !== paper.summary.strongest_baseline) {
    throw new Error('The research comparison is not bound to the validation baseline');
  }
  const stat = (profile, base, metric, ...args) => bounded(matched(profile.summary, base, metric, ...args), 100);
  const paperStats = [['p10_satisfaction', 'p10 满足率'], ['critical_loss', '关键损失']].map(([metric, label]) =>
    ({label, ...stat(paper, baseline, metric)}));
  const gates = paper.summary.gates;
  const outcomes = gateSpecs.map(([key, label, scale, unit]) => {
    const g = gates.criteria[key];
    if (!Object.hasOwn(decisions, g.status)) throw new Error(`Unknown gate status: ${g.status}`);
    const value = g.value === null ? null : finite(g.value) * scale, threshold = finite(g.threshold) * scale;
    const display = value !== null && value !== threshold && num(value) === num(threshold)
      ? `${value < threshold ? '略低于' : '略高于'} ${num(threshold)}` : num(value);
    return {label, unit, value, display, threshold,
      operator: ({'<=': '≤', '>=': '≥', '>': '>', '<': '<'})[g.operator],
      status: key === 'planning_p95_s' && g.status === 'failed' ? '超时' : decisions[g.status]};
  });
  const passed = Object.values(gates.criteria).filter(g => g.status === 'passed').length;
  const verdict = {passed: '首次云端实测五项均达标', failed: `首次云端实测 ${passed}/${outcomes.length} 项达标`, indeterminate: '首次云端实测的联合判定不可判定'}[gates.status];
  if (!verdict) throw new Error(`Unexpected overall paper verdict: ${gates.status}`);
  const continuity = gates.critical_continuity_improved === null ? '关键连续性改善不可判定' :
    (gates.critical_continuity_improved ? '关键损失差的区间上界小于零' : '关键损失的严格改善条件未满足');
  const perScene = Object.entries(scenes).map(([id, label]) => ({label, p10: stat(paper, baseline, 'p10_satisfaction', 'main', 'scenario', id),
    loss: stat(paper, baseline, 'critical_loss', 'main', 'scenario', id)}));
  const abStats = Object.entries(ablations).map(([variant, label]) => ({label, ...stat(ablation, risk, 'p10_satisfaction', variant, 'overall', null, 'reference')}));
  const tleStats = ['phase_0', 'phase_5400'].map((v, i) => ({label: i ? 't₀ + 90 min' : 't₀', ...stat(tle, baseline, 'p10_satisfaction', v)}));
  const timing = [8, 64].map(U => unique(scaling.summary.configs, `scaling U=${U}, H=6, K=4`, c => c.U === U && c.H === 6 && c.K === 4).phases_ms.decision_ms);
  const failure = unique(paper.summary.rows, 'hotspot/3001/risk_aware_mpc', r => r.seed === 3001 && r.scenario_id === 'hotspot' && r.policy_id === risk && r.variant === 'main');
  const t = e.timing_followup;
  const conversion = t ? {
    status: t.estimate_below_threshold ? '通过' : '未通过',
    note: `换算后：假定同一完整负载下每次规划均提速 ${t.assumed_speedup.toFixed(2)} 倍，云端实测 p95 ${t.cloud_gate.value.toFixed(2)} s ÷ ${t.assumed_speedup.toFixed(2)} = ${t.estimated_p95_s.toFixed(2)} s（门槛 ${t.cloud_gate.operator} ${t.cloud_gate.threshold} s）。`,
  } : null;
  return {e, baseline, baseName: names[baseline], paperStats, perScene, outcomes, verdict, continuity, abStats, tleStats, timing, conversion,
    failure, refs: refIds.map(id => unique(e.references, `reference ${id}`, r => r.id === id)),
    frozen: e.selection.policies[risk], executionMbb: stat(ablation, risk, 'p10_satisfaction', 'execution_mbb', 'overall', null, 'execution_bbm')};
}

export function narrative(v) {
  const {e} = v, {paper} = e.profiles;
  const spoken = (p, unit = '个百分点') => `${p.label}的配对差为${num(p.value)}${p.value === null ? '' : unit}，95%区间${interval(p)}，有效种子数${p.n}/${p.expected}`;
  const t = e.timing_followup;
  const scaling = v.timing.map((r, i) => `${i ? 64 : 8} 个终端为 ${num(r.p95)} 毫秒（${r.n} 次采样）`).join('，');
  const timingReadout = t
    ? `优化版新云端完整 ${t.cloud_cases} 个案例的规划 p95 为 ${t.cloud_gate.value.toFixed(2)} 秒。笔记本实测 ${t.laptop_cases} 个案例，p95 为 ${t.laptop_p95_s.toFixed(2)} 秒。\n\n规划时限（条件估算）：${v.conversion.status}*\n\n* ${v.conversion.note}`
    : `固定快照、仅改变用户数时，整次决策的 p95：${scaling}。计时从预测开始，到第一段分配结束。`;
  return {
    verdict: v.verdict, baseline: v.baseName,
    freeze: `H=${v.frozen.horizon_steps}、K=${v.frozen.candidate_limit}、q=${v.frozen.risk_quantile}`,
    primary: v.paperStats.map(p => spoken(p)).join('；'), continuity: v.continuity,
    gateReadout: v.outcomes.map(r => `${r.label}为${r.display}${r.value === null ? '' : r.unit}，${r.status}`).join('；'),
    ablationReadout: v.abStats.map(p => spoken(p)).join('；'), mbbReadout: spoken({label: '执行 MBB 相对 BBM', ...v.executionMbb}),
    timingReadout,
    tleReadout: v.tleStats.map(p => spoken(p)).join('；'),
    failureReadout: `热点种子 3001 的风险策略记录了 ${v.failure.confirmation_failure_count} 次确认失败、${v.failure.capacity_rejection_count} 次容量拒绝、${v.failure.solver_fallback_count} 次求解回退`,
    sceneReadout: v.perScene.map(s => `${s.label}：p10 差 ${estimate(s.p10)}，损失差 ${estimate(s.loss)}`).join('；'),
    refsReadout: v.refs.map(r => `${r.id}：${r.status === 'available' ? `${r.method}（${r.section}）` : '此版原文未取得。'}`).join('\n'),
    refsFull: v.refs.map(r => `${r.authors.join(', ')}. ${r.title}. ${r.publication}, ${r.year}, ${r.version}. ${r.url}。${r.status === 'available' ? '原文位置：' + r.section : '原文未取得'}。${r.original_verification === 'source_workspace_receipt' ? '原文哈希由源工作区核验；本包仅分发固定链接与核验凭据。' : ''}`).join('\n'),
    reproducibility: `Python ${paper.manifest.environment.python}；SciPy ${paper.manifest.dependencies.scipy}；数值代码 ${paper.manifest.code_hash}；选择 ${paper.manifest.selection_hash}；校准 ${paper.manifest.calibration_hash}；TLE 原文 ${e.tle.raw_sha256}，选中集 ${e.tle.selected_sha256}`,
    citations: Object.fromEntries(Object.entries(e.profiles).map(([k, p]) => [k, `${k}/${p.manifest.benchmark_id}；manifest SHA-256 ${p.manifest_sha256}`])),
  };
}
