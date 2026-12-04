import { useRef, useState, type FormEvent } from 'react';
import { Accordion, AccordionItem, Button, Select, TextInput, Tile } from '@carbon/react';
import { ArrowRight, SettingsAdjust } from '@carbon/icons-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { HttpError, post, type Catalog, type Experiment, type NumericField, type RunItem } from './client';
import { ContextInfo, ErrorBox, WorkflowHeader } from './common';

type Draft = Omit<Experiment, NumericField> & Record<NumericField, string>;
type Issues = Partial<Record<keyof Experiment, string>>;
const numbers: { key: NumericField; label: string; unit: string }[] = [
  { key: 'terminal_count', label: '终端数', unit: '个' },
  { key: 'duration_s', label: '模拟时长', unit: 's' },
  { key: 'seed', label: '随机种子', unit: '' },
  { key: 'horizon_steps', label: '规划窗口 H', unit: '步' },
  { key: 'candidate_limit', label: '候选上限 K', unit: '星 / 层' },
];
const compatible = (scenario: string, dataset: Catalog['datasets'][number]) => (scenario === 'tiny') === (dataset.kind === 'fixture');
function initial(catalog: Catalog): Draft {
  const d = catalog.defaults;
  return { ...d, seed: String(d.seed), duration_s: String(d.duration_s), terminal_count: String(d.terminal_count), horizon_steps: String(d.horizon_steps), candidate_limit: String(d.candidate_limit) };
}
function validate(draft: Draft, catalog: Catalog): Issues {
  const issues: Issues = {};
  for (const { key, label } of numbers) {
    const [min, max] = catalog.limits[key];
    const n = Number(draft[key]);
    if (!draft[key].trim() || !Number.isFinite(n) || n < min || n > max || (key !== 'duration_s' && !Number.isInteger(n))) {
      issues[key] = `${label}应为 ${min} 至 ${max} 范围内的${key === 'duration_s' ? '有效秒数' : '整数'}。`;
    }
  }
  const ticks = Number(draft.duration_s) / catalog.assumptions.dt_sim;
  if (!issues.duration_s && Math.abs(ticks - Math.round(ticks)) > 1e-8) issues.duration_s = `时长须为仿真微步 ${catalog.assumptions.dt_sim} s 的整倍数。`;
  const dataset = catalog.datasets.find(d => d.id === draft.orbit_dataset_id);
  if (!catalog.scenarios.some(s => s.id === draft.scenario_id)) issues.scenario_id = '请选择已注册的场景。';
  if (!dataset || !compatible(draft.scenario_id, dataset)) issues.orbit_dataset_id = '场景没有匹配的轨道数据集。';
  if (!draft.policy_ids.length) issues.policy_ids = '请至少选择一种策略。';
  if (draft.policy_ids.includes('risk_aware_mpc') && !dataset?.calibration) issues.policy_ids = '此数据集未注册匹配的校准库；请取消风险感知策略或更换数据集。';
  if (dataset?.kind === 'tle' && !issues.duration_s && !issues.horizon_steps) {
    const { dt_sim, dt_plan, confirm_delay_s } = catalog.assumptions;
    const tailTicks = Math.ceil((Number(draft.horizon_steps) * dt_plan + confirm_delay_s) / dt_sim - 1e-10);
    const end = Number(draft.duration_s) + tailTicks * dt_sim;
    if (!dataset.valid_windows_s?.some(([a, b]) => a <= 0 && end <= b)) issues.duration_s = `冻结 TLE 窗口需从 0 s 覆盖至 ${end} s（含预测尾段）。请缩短时长或规划窗口。`;
  }
  return issues;
}
export function CreateExperiment({ catalog, blocked = false }: { catalog: Catalog; blocked?: boolean }) {
  const [draft, setDraft] = useState(() => initial(catalog));
  const [attempted, setAttempted] = useState(false);
  const [serverIssues, setServerIssues] = useState<Issues>({});
  const posting = useRef(false);
  const cache = useQueryClient();
  const navigate = useNavigate();
  const create = useMutation({
    mutationFn: (input: Experiment) => post<RunItem>('/runs', input),
    onSuccess: run => {
      cache.setQueryData(['run', run.run_id], run);
      void cache.invalidateQueries({ queryKey: ['listing', 'runs'] });
      navigate(`/runs/${encodeURIComponent(run.run_id)}`);
    },
    onError: error => {
      posting.current = false;
      if (!(error instanceof HttpError)) return;
      const fields: Issues = {};
      for (const item of error.problem.details) {
        const key = item?.field?.replace(/^body\./, '').split(/[.[]/)[0];
        if (key && Object.hasOwn(draft, key) && item.message) fields[key as keyof Experiment] = item.message;
      }
      setServerIssues(fields);
      focusFirst(Object.keys(fields)[0]);
    },
  });
  const validation = validate(draft, catalog);
  const issues = { ...(attempted ? validation : {}), ...serverIssues };
  const dataset = catalog.datasets.find(d => d.id === draft.orbit_dataset_id);
  function change(patch: Partial<Draft>) {
    if (posting.current) return;
    setDraft(old => ({ ...old, ...patch }));
    setServerIssues({});
    create.reset();
  }
  function chooseScenario(scenario_id: string) {
    const allowed = catalog.datasets.filter(d => compatible(scenario_id, d));
    const next = allowed.find(d => d.id === draft.orbit_dataset_id) ?? allowed.find(d => d.id === catalog.defaults.orbit_dataset_id) ?? allowed[0];
    change({ scenario_id, orbit_dataset_id: next?.id ?? '' });
  }
  function focusFirst(field?: string) {
    if (field) requestAnimationFrame(() => document.getElementById(`field-${field}`)?.focus());
  }
  function submit(event: FormEvent) {
    event.preventDefault();
    if (posting.current || blocked) return;
    setAttempted(true);
    if (Object.keys(validation).length) { focusFirst(Object.keys(validation)[0]); return; }
    posting.current = true;
    create.mutate({ ...draft, duration_s: Number(draft.duration_s), terminal_count: Number(draft.terminal_count), seed: Number(draft.seed), horizon_steps: Number(draft.horizon_steps), candidate_limit: Number(draft.candidate_limit) });
  }
  function fieldProps(key: keyof Experiment) {
    return { id: `field-${key}`, disabled: create.isPending, invalid: !!issues[key], invalidText: issues[key] };
  }
  const riskUnavailable = !dataset?.calibration;
  return <>
    <WorkflowHeader context="实验设计" title="新建实验"/>
    <form className="wf-form" noValidate onSubmit={submit}>
      <div className="wf-sections">
        <fieldset className="wf-fields" aria-labelledby="scenario-orbit-heading">
          <ContextInfo label="场景与轨道说明" heading={<h2 id="scenario-orbit-heading">场景与轨道</h2>}>
            <p>{catalog.scenarios.find(s => s.id === draft.scenario_id)?.description}</p>
            {dataset?.kind === 'fixture' && <p>夹具用途：功能验证。</p>}
          </ContextInfo>
          <div className="wf-field-grid">
            <Select {...fieldProps('scenario_id')} labelText="实验场景" value={draft.scenario_id}
              onChange={e => chooseScenario(e.target.value)}>
              {catalog.scenarios.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
            </Select>
            <Select {...fieldProps('orbit_dataset_id')} labelText="轨道数据集" value={draft.orbit_dataset_id}
              helperText={dataset?.kind === 'tle'
                ? `冻结窗口（相对历元）：${dataset.valid_windows_s?.map(([lo, hi]) => `[${lo}, ${hi}] s`).join('、') || '未提供'}。实验从 0 s 开始。`
                : undefined}
              onChange={e => change({ orbit_dataset_id: e.target.value })}>
              {!dataset && <option value="">无匹配数据集</option>}
              {catalog.datasets.map(d => <option key={d.id} value={d.id} disabled={!compatible(draft.scenario_id, d)}>{d.label}</option>)}
            </Select>
          </div>
        </fieldset>
        <fieldset className="wf-fields">
          <legend>运行参数</legend>
          <div className="wf-field-grid wf-numbers">
            {numbers.map(({ key, label, unit }) => <TextInput key={key} {...fieldProps(key)}
              type="number" labelText={label} inputMode={key === 'duration_s' ? 'decimal' : 'numeric'}
              min={catalog.limits[key][0]} max={catalog.limits[key][1]} step={key === 'duration_s' ? catalog.assumptions.dt_sim : 1}
              value={draft[key]} onChange={e => change({ [key]: e.target.value })}
              helperText={`${catalog.limits[key].join(' – ')}${unit ? ` ${unit}` : ''}${key === 'duration_s' ? `，步长 ${catalog.assumptions.dt_sim} s` : ''}`}
              {...(issues[key] && { 'aria-describedby': `field-${key}-error-msg` })}/>)}
          </div>
        </fieldset>
        <fieldset id="field-policy_ids" className="wf-fields" tabIndex={-1} disabled={create.isPending}
          aria-invalid={!!issues.policy_ids} aria-describedby={issues.policy_ids ? 'policy-error' : undefined}>
          <legend>对照策略（至少一种）</legend>
          {issues.policy_ids && <p id="policy-error" className="wf-field-error">{issues.policy_ids}</p>}
          <div className="wf-policies">
            {catalog.policies.map(p => {
              const checked = draft.policy_ids.includes(p.id);
              const unavailable = p.id === 'risk_aware_mpc' && riskUnavailable;
              return <label key={p.id} className="wf-policy">
                <input type="checkbox" checked={checked} disabled={unavailable && !checked}
                  onChange={e => change({ policy_ids: e.target.checked ? [...draft.policy_ids, p.id] : draft.policy_ids.filter(id => id !== p.id) })}/>
                <span>{p.label}<code>{p.id}</code>{unavailable && <small>无匹配校准库</small>}</span>
                <i aria-hidden="true" style={{ backgroundColor: p.color }}/>
              </label>;
            })}
          </div>
        </fieldset>
      </div>
      <aside className="wf-summary" aria-labelledby="conditions-title">
        <Tile>
          <div className="wf-summary-head"><p className="kicker">配置核对</p><SettingsAdjust size={20} aria-hidden="true"/></div>
          <ContextInfo label="实验条件说明" heading={<h2 id="conditions-title">实验条件</h2>}>
            各策略共享同一组外生输入、准入与调度规则。{dataset?.kind === 'tle' && '轨道来自冻结 TLE；天气、业务和容量由模型设定。'}
          </ContextInfo>
          <dl className="wf-keys">
            <div><dt>对照策略</dt><dd>{draft.policy_ids.length} 种</dd></div>
            <div><dt>基准卫星带宽</dt><dd>{catalog.assumptions.bandwidth_hz / 1e6} MHz</dd></div>
            <div><dt>仿真微步</dt><dd>{catalog.assumptions.dt_sim} s</dd></div>
            <div><dt>规划周期</dt><dd>{catalog.assumptions.dt_plan} s</dd></div>
            <div><dt>确认延迟</dt><dd>{catalog.assumptions.confirm_delay_s} s</dd></div>
            <div><dt>校准用途</dt><dd>{dataset?.calibration?.purpose ?? '未注册'}</dd></div>
          </dl>
          <Accordion className="wf-disclosures" size="sm">
            <AccordionItem title="基准网关容量"><dl className="wf-keys">{catalog.assumptions.gateways.map(g => <div key={g.id}><dt>{g.id}</dt><dd>{g.capacity_bps / 1e6} Mbit/s</dd></div>)}</dl></AccordionItem>
            {dataset?.calibration && <AccordionItem title="校准库指纹"><code className="wf-hash">SHA-256 · {dataset.calibration.sha256}</code></AccordionItem>}
          </Accordion>
          {create.isError && <ErrorBox error={create.error}/>}
          {attempted && Object.keys(validation).length > 0 && <p role="alert" className="wf-field-error">请检查标注的字段后重试。</p>}
          {blocked && <p role="alert" className="wf-field-error">服务恢复受阻，暂不能提交。</p>}
        </Tile>
        <Button type="submit" className="wf-submit" renderIcon={ArrowRight} disabled={create.isPending || create.isSuccess || blocked}>
          {create.isPending ? '正在提交…' : '提交实验'}
        </Button>
      </aside>
    </form>
  </>;
}
