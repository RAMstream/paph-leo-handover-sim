import type { BenchmarkItem, Catalog, RunItem } from './client'

export type Value = number | null
export type Pair = [Value, Value] | null
export type Terminal = { id: string; site_id: string }
export type PolicyMetrics = {
  critical_loss: Value; critical_unserved_ue_time_ratio: Value; goodput_bps: Value; jain: Value;
  p10_satisfaction: Value; p95_one_way_delay_ms: Value; planning_p95_s: Value; critical_pending_ratio: Value;
  capacity_rejection_count: Value; confirmation_failure_count: Value; solver_fallback_count: Value; solver_limit_count: Value;
  satellite_utilization: Record<string, Value>; gateway_utilization: Record<string, Value>;
  terminals: {id: string; satisfaction: Value}[];
}
export type PolicyResult = { status: 'succeeded'; metrics: PolicyMetrics } | { status: 'failed'; error: string }
export type Summary = {run: RunItem; axes: {terminal_ids: string[]; site_ids: string[]; sat_ids: string[]; gateway_ids: string[]}; terminals: Terminal[]; policies: Record<string, PolicyResult>; artifacts: string[]; calibration_hash: string | null; code_hash: string}
export type Route = { sat_id: string; gateway_id: string }
export type Frame = { time_s: number; terminals: (Terminal & {active: Route | null; pending: Route | null; confirm_at_s: Value; queue_bits: Value})[]; candidates: {site_id: string; sat_id: string; elevation_deg: Value; remaining_visible_s: Value; slant_range_km?: Value}[]; satellites: {id: string; budget_s: Value; used_s: Value; reserved_s: Value}[]; gateways: {id: string; budget_bits: Value; used_bits: Value; reserved_bits: Value}[] }
export type Bucket = {start_s: number; end_s: number; queue_bits: Pair; goodput_bps: Pair; outage: Pair; sat_util: Pair; gateway_util: Pair; markers: Record<string, number>}
export type Trace = {from_s: number; to_s: number; buckets: Bucket[]; frame: Frame}
export type TraceEvent = {event_id: number; type: string; time_s: number; ue_id?: string; reason?: string; target?: Route; previous?: Route; active?: Route; trigger?: string; action?: string; confirm_at_s?: Value}
export type EventPage = {items: TraceEvent[]; next_after: number | null}
export type CaseRow = {case_id: string; status: string; scenario_id: string | null; policy_id: string; variant: string; terminal_count: Value; seed: Value; timing_status: string; error: string | null; solver_limit_count?: Value; solver_fallback_count?: Value; p10_satisfaction?: Value; critical_loss?: Value}
export type Stat = {scope: string; scenario_id: string | null; variant: string; baseline_variant: string; policy_id: string; baseline_id: string; metric: string; expected_n: number; n: number; failed_pairs: number; failed_case_pairs: number; undefined_pairs: number; absolute_diff: Value; relative_diff: Value; absolute_ci: Pair; relative_ci: Pair}
export type ComparisonReport = {benchmark: BenchmarkItem; status: string; profile: string; rows: CaseRow[]; statistics: Stat[]; strongest_baseline: string | null; bootstrap: {resamples: number; confidence: Value; seed: number}; failures: {cases: number; policies: number; timings: number; timings_not_run: number}; gates: {status: string; critical_continuity_improved: boolean | null; registered_design_matches: boolean | null; planning_p95_s: Value; planning_decision_count: number; criteria: Record<string,{status: string; statistic: string; operator: string; threshold: number; value: Value}>}}
export type ScaleReport = {benchmark: BenchmarkItem; profile: {scenario_id: string; warmup: number; samples: number}; policy_id: string; precomputation_ms: Value; sample_file_write_ms: Value; configs: {config_id: string; U: number; H: number; K: number; active_ues: number; phases_ms: Record<string,{n: number; median: Value; p95: Value; p99: Value; max: Value}>; memory: {baseline_rss_kib: Value; peak_rss_kib: Value; incremental_peak_kib: Value}}[]}

const display = new Intl.NumberFormat('zh-CN', {maximumSignificantDigits: 5})
const integer = new Intl.NumberFormat('zh-CN')
export const missing = '未定义'
export function numeric(v: number | null | undefined, scale = 1): number | null {
  return typeof v === 'number' && Number.isFinite(v * scale) ? v * scale : null
}
export function measure(v: number | null | undefined, scale = 1, unit = '') {
  const x = numeric(v, scale)
  return x === null ? missing : (Number.isSafeInteger(x) ? integer : display).format(x) + unit
}
export function interval(bounds: Pair, scale = 1, unit = '') {
  if (!bounds || bounds[0] == null || bounds[1] == null) return missing
  return `[${measure(bounds[0], scale)}, ${measure(bounds[1], scale)}]${unit}`
}
export const percent = (v: number | null | undefined) => measure(v, 100, '%')
export const policyLabel = (catalog: Catalog, id: string) => catalog.policies.find(p => p.id === id)?.label ?? id
export const policyColor = (catalog: Catalog, id: string) => catalog.policies.find(p => p.id === id)?.color ?? '#aaaaaa'
export const metricLabels: Record<string, string> = {
  p10_satisfaction: 'UE 满足率 p10（比例）', critical_loss: '关键损失（比例）', goodput_bps: '有效吞吐（bit/s）', p95_one_way_delay_ms: '单向时延 p95（ms）', jain: 'Jain 公平指数', critical_pending_ratio: '关键待交付（比例）', critical_unserved_ue_time_ratio: '关键未服务 UE-time（比例）', critical_shortage_ue_s: '关键服务不足（UE·s）', service_debt_bits: '服务欠账（bit）', worst_satisfaction: '最低满足率（比例）', capacity_rejection_count: '容量拒绝（次）', confirmation_failure_count: '确认失败（次）', satellite_switch_count: '卫星切换（次）', gateway_switch_count: '网关切换（次）', reconnection_count: '重新接入（次）', physical_path_loss_count: '物理路径失效（次）', constraint_violation_count: '约束违例（次）', planning_p95_s: '规划 p95（s）',
}
export function selectRows(rows: CaseRow[], scenario: string, size: string) {
  return rows.filter(r => (!scenario || r.scenario_id === scenario) && (!size || r.terminal_count === Number(size)))
}
// Stored intervals belong to their original seed blocks. Do not attach an interval
// to a population subset merely because the same metric/strategy name appears.
export function selectStats(stats: Stat[], rows: CaseRow[], scenario: string, size: string, metric: string) {
  return stats.filter(s => {
    if (s.metric !== metric || (scenario ? s.scope !== 'scenario' || s.scenario_id !== scenario : s.scope !== 'overall')) return false
    if (!size) return true
    const arms = rows.filter(r => (!scenario || r.scenario_id === scenario) &&
      ((r.policy_id === s.policy_id && r.variant === s.variant) || (r.policy_id === s.baseline_id && r.variant === s.baseline_variant)))
    return arms.length > 0 && arms.every(r => r.terminal_count === Number(size))
  })
}
export function statusText(status: string) {
  return ({succeeded: '已完成', incomplete: '不完整', failed: '失败', passed: '通过', indeterminate: '不可判定', not_applicable: '不适用', not_run: '未运行'} as Record<string,string>)[status] ?? status
}
