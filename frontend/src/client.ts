export const apiBase = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/+$/, '');

export interface Experiment {
  scenario_id: string;
  policy_ids: string[];
  seed: number;
  duration_s: number;
  terminal_count: number;
  orbit_dataset_id: string;
  horizon_steps: number;
  candidate_limit: number;
}
export type NumericField = Exclude<keyof Experiment, 'scenario_id' | 'policy_ids' | 'orbit_dataset_id'>;
export interface Catalog {
  scenarios: { id: string; label: string; description: string }[];
  policies: { id: string; label: string; color: string }[];
  datasets: {
    id: string; label: string; kind: 'synthetic' | 'fixture' | 'tle';
    calibration: { purpose: string; sha256: string } | null;
    valid_windows_s?: number[][];
  }[];
  defaults: Experiment;
  limits: Record<NumericField, [number, number]>;
  assumptions: { bandwidth_hz: number; gateways: { id: string; capacity_bps: number }[]; dt_sim: number; dt_plan: number; confirm_delay_s: number };
}
export type RunStatus = 'queued' | 'running' | 'succeeded' | 'incomplete' | 'failed' | 'cancelled';
export interface RunItem {
  run_id: string; status: RunStatus; scenario_id: string; policy_ids: string[];
  seed: number; duration_s: number; terminal_count: number; orbit_dataset_id: string; created_at: string | null;
  progress: null | { completed_policies: number; total_policies: number; policy_id: string | null; tick: number; total_ticks: number };
  error: string | null; benchmark_id?: string | null; artifacts?: string[]; wall_time_s?: number | null;
}
export interface BenchmarkItem {
  benchmark_id: string; profile: string; status: string; expected_case_count: number; case_count: number;
  cases: { case_id: string; run_id: string; status: string; scenario_id: string; terminal_count: number }[];
  artifacts: string[];
}
export interface Page<T> { items: T[]; next_cursor: string | null }
interface ApiProblem { code: string; message: string; details: { field?: string; message?: string }[] }
export class HttpError extends Error {
  constructor(public readonly status: number, public readonly problem: ApiProblem) {
    super(problem.message);
    this.name = 'HttpError';
  }
}
async function request<T>(path: string, init: RequestInit): Promise<T> {
  const response = await fetch(apiBase + path, init);
  if (response.ok) return response.json() as Promise<T>;
  const envelope = await response.json().catch(() => null);
  const error = envelope?.error;
  throw new HttpError(response.status, {
    message: typeof error?.message === 'string' ? error.message : `请求未成功（HTTP ${response.status}）`,
    code: typeof error?.code === 'string' ? error.code : 'http_error',
    details: Array.isArray(error?.details) ? error.details : [],
  });
}
export function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  return request(path, { signal, headers: { Accept: 'application/json' } });
}
export function post<T>(path: string, body?: unknown): Promise<T> {
  return request(path, body === undefined ? { method: 'POST' } : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}
export function download(kind: 'runs' | 'benchmarks', id: string, key: string): string {
  return `${apiBase}/${kind}/${encodeURIComponent(id)}/artifacts/${encodeURIComponent(key)}`;
}
