import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiBase, type Catalog, type RunItem } from './client';
import { CreateExperiment } from './CreateExperiment';
import { RunDetail } from './RunPage';

const catalog: Catalog = {
  scenarios: [{ id: 'nominal', label: '普通场景', description: '均匀需求。' }, { id: 'tiny', label: '小图场景', description: '两星竞争。' }],
  policies: [{ id: 'strongest_signal', label: '最高仰角', color: '#38595d' }, { id: 'risk_aware_mpc', label: '风险感知协同规划', color: '#698271' }],
  datasets: [
    { id: 'synthetic', label: '合成星座', kind: 'synthetic', calibration: { purpose: 'demo', sha256: 'test' } },
    { id: 'fixture', label: '固定夹具', kind: 'fixture', calibration: null },
    { id: 'frozen', label: '冻结 TLE', kind: 'tle', calibration: null, valid_windows_s: [[-20, 38], [80, 140]] },
  ],
  defaults: { scenario_id: 'nominal', policy_ids: ['strongest_signal'], seed: 42, duration_s: 20, terminal_count: 2, orbit_dataset_id: 'synthetic', horizon_steps: 4, candidate_limit: 2 },
  limits: { duration_s: [10, 900], terminal_count: [1, 64], horizon_steps: [1, 18], candidate_limit: [1, 10], seed: [0, 4294967295] },
  assumptions: { bandwidth_hz: 5e6, gateways: [{ id: 'G', capacity_bps: 1e8 }], dt_sim: .5, dt_plan: 5, confirm_delay_s: .5 },
};
const run: RunItem = { ...catalog.defaults, run_id: 'task-42', status: 'queued', created_at: null, progress: null, error: null };
const clients: QueryClient[] = [];
function mount(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}><MemoryRouter>{ui}</MemoryRouter></QueryClientProvider>);
}
afterEach(() => { cleanup(); for (const client of clients.splice(0)) client.clear(); vi.useRealTimers(); vi.unstubAllGlobals(); });
function Destination() { const { id } = useParams(); return <h1>任务 {id}</h1>; }
function form() {
  return mount(<Routes><Route path="/" element={<CreateExperiment catalog={catalog}/>} /><Route path="/runs/:id" element={<Destination/>}/></Routes>);
}
describe('实验配置', () => {
  it('keeps tiny paired with its fixture and submits the displayed configuration only once', async () => {
    const response = Promise.withResolvers<Response>();
    const fetch = vi.fn<typeof globalThis.fetch>(() => response.promise);
    vi.stubGlobal('fetch', fetch);
    form();
    fireEvent.change(screen.getByLabelText('实验场景'), { target: { value: 'tiny' } });
    expect((screen.getByLabelText('轨道数据集') as HTMLSelectElement).value).toBe('fixture');
    expect((screen.getByRole('option', { name: '冻结 TLE' }) as HTMLOptionElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('实验场景'), { target: { value: 'nominal' } });
    expect((screen.getByLabelText('轨道数据集') as HTMLSelectElement).value).toBe('synthetic');
    fireEvent.change(screen.getByLabelText('实验场景'), { target: { value: 'tiny' } });
    fireEvent.change(screen.getByLabelText('随机种子'), { target: { value: '0' } });
    const button = screen.getByRole('button', { name: '提交实验' }) as HTMLButtonElement;
    act(() => { fireEvent.submit(button.form!); fireEvent.submit(button.form!); });
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    const [url, init] = fetch.mock.calls[0];
    expect([url, init?.method]).toEqual([`${apiBase}/runs`, 'POST']);
    expect(JSON.parse(init?.body as string)).toEqual({ ...catalog.defaults, seed: 0, scenario_id: 'tiny', orbit_dataset_id: 'fixture' });
    expect(button.disabled).toBe(true);
    await act(async () => response.resolve(Response.json(run, { status: 202 })));
    expect(await screen.findByRole('heading', { name: '任务 task-42' })).toBeTruthy();
  });
  it('blocks risk without a matching library, uncovered TLE forecast tails, and invalid counts', () => {
    const fetch = vi.fn(); vi.stubGlobal('fetch', fetch);
    form();
    fireEvent.click(screen.getByRole('checkbox', { name: /风险感知/ }));
    fireEvent.change(screen.getByLabelText('轨道数据集'), { target: { value: 'frozen' } });
    expect(screen.getByRole('combobox', { name: '轨道数据集', description: /\[-20, 38\] s、\[80, 140\] s/ })).toBeTruthy();
    fireEvent.change(screen.getByLabelText('终端数'), { target: { value: '65' } });
    fireEvent.click(screen.getByRole('button', { name: '提交实验' }));
    expect(screen.getByText(/此数据集未注册匹配的校准库/)).toBeTruthy();
    expect(screen.getByText(/覆盖至 40.5 s/)).toBeTruthy();
    expect(screen.getByLabelText('终端数').getAttribute('aria-invalid')).toBe('true');
    expect(fetch).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('checkbox', { name: /风险感知/ }));
    expect((screen.getByRole('checkbox', { name: /风险感知/ }) as HTMLInputElement).disabled).toBe(true);
  });
  it('points a server validation error to its control and permits a corrected resubmission', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(Response.json({ error: { code: 'invalid', message: '参数无效', details: [{ field: 'duration_s', message: '超出当前冻结窗口' }] } }, { status: 422 })).mockResolvedValueOnce(Response.json(run));
    vi.stubGlobal('fetch', fetch); form();
    fireEvent.click(screen.getByRole('button', { name: '提交实验' }));
    const message = await screen.findByText('超出当前冻结窗口');
    expect(screen.getByLabelText('模拟时长').getAttribute('aria-describedby')?.split(' ')).toContain(message.id);
    fireEvent.change(screen.getByLabelText('模拟时长'), { target: { value: '12' } });
    expect(screen.queryByText('超出当前冻结窗口')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '提交实验' }));
    expect(await screen.findByRole('heading', { name: '任务 task-42' })).toBeTruthy();
  });
});
describe('已提交任务', () => {
  it('polls actual progress while active; stops reads and removes cancel when the task fails', async () => {
    vi.useFakeTimers();
    const fetch = vi.fn().mockImplementationOnce(() => Promise.resolve(Response.json(run)))
      .mockImplementationOnce(() => Promise.resolve(Response.json({ ...run, status: 'running', progress: { completed_policies: 0, total_policies: 1, policy_id: 'strongest_signal', tick: 7, total_ticks: 40 } })))
      .mockImplementationOnce(() => Promise.resolve(Response.json({ ...run, status: 'failed', error: '输入校验失败' })));
    vi.stubGlobal('fetch', fetch);
    mount(<RunDetail catalog={catalog} id={run.run_id}/>);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    expect(screen.getByRole('heading', { name: '等待执行' })).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    const ticks = screen.getByRole('progressbar', { name: /当前策略微步/ }) as HTMLProgressElement;
    expect([ticks.value, ticks.max]).toEqual([7, 40]);
    await act(async () => { await vi.advanceTimersByTimeAsync(500); });
    expect(screen.getByText('输入校验失败')).toBeTruthy();
    expect(screen.queryByRole('button', { name: '取消任务' })).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(fetch).toHaveBeenCalledTimes(3);
  });
  it('updates queued cancellation from the server response without showing a result viewer', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(Response.json(run)).mockResolvedValueOnce(Response.json({ ...run, status: 'cancelled' }));
    vi.stubGlobal('fetch', fetch); mount(<RunDetail catalog={catalog} id={run.run_id}/>);
    fireEvent.click(await screen.findByRole('button', { name: '取消任务' }));
    expect(await screen.findByRole('heading', { name: '任务已取消' })).toBeTruthy();
    expect(fetch).toHaveBeenLastCalledWith(`${apiBase}/runs/task-42/cancel`, { method: 'POST' });
    expect(screen.queryByRole('button', { name: '取消任务' })).toBeNull();
  });
});
