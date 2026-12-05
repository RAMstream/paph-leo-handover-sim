import { lazy, Suspense, useRef } from 'react';
import { Button, InlineNotification, Tile } from '@carbon/react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Link, useParams } from 'react-router-dom';
import { post, type Catalog, type RunItem } from './client';
import { ContextInfo, datasetLabel, dateLabel, ErrorBox, isActive, Loading, policyLabel, scenarioLabel, Status, useRun, WorkflowHeader } from './common';

const RunResults = lazy(() => import('./Results').then(module => ({ default: module.RunResults })));
function RunProgress({ id, label, value, max }: { id: string; label: string; value: number; max: number }) {
  return <div className="wf-progress-item">
    <span id={`${id}-label`}>{label}</span>
    <strong>{value} / {max}</strong>
    {max > 0 && <progress id={id} aria-labelledby={`${id}-label`} value={value} max={max}/>}
  </div>;
}
export function RunPage({ catalog }: { catalog: Catalog }) {
  const { id = '' } = useParams();
  return <RunDetail id={id} key={id} catalog={catalog}/>;
}
export function RunDetail({ id, catalog }: { id: string; catalog: Catalog }) {
  const query = useRun(id);
  const run = query.data;
  const client = useQueryClient();
  const cancelling = useRef(false);
  const cancel = useMutation({
    mutationFn: () => post<RunItem>(`/runs/${encodeURIComponent(id)}/cancel`),
    onSuccess: async updated => {
      await client.cancelQueries({ queryKey: ['run', id], exact: true });
      client.setQueryData(['run', id], updated);
      void client.invalidateQueries({ queryKey: ['listing', 'runs'] });
    },
    onError: () => { cancelling.current = false; },
  });
  if (!run) return query.error ? <ErrorBox error={query.error} retry={() => void query.refetch()}/> : <Loading>正在读取任务…</Loading>;
  const active = isActive(run.status);
  const published = run.status === 'succeeded' || run.status === 'incomplete';
  const progress = run.progress;
  return <>
    <WorkflowHeader context="运行详情" title={scenarioLabel(catalog, run.scenario_id)} status={<Status value={run.status}/>}
      action={active && <Button type="button" kind="danger--tertiary" size="sm" disabled={cancel.isPending || cancel.isSuccess}
        onClick={() => { if (!cancelling.current) { cancelling.current = true; cancel.mutate(); } }}>
        {cancel.isPending ? '正在请求取消…' : cancel.isSuccess ? '已请求取消' : '取消任务'}
      </Button>}>
      <div className="wf-meta">
        <span>运行 ID <code>{run.run_id}</code></span>
        <span>创建于 <time dateTime={run.created_at ?? undefined}>{dateLabel(run.created_at)}</time></span>
        {run.benchmark_id && <Link to={`/benchmarks/${encodeURIComponent(run.benchmark_id)}`}>所属基准实验</Link>}
      </div>
    </WorkflowHeader>
    <div className="wf-evidence">
      <Tile>
        <p className="kicker">场景配置</p>
        <dl className="wf-facts">
          <div><dt>模拟时长</dt><dd>{run.duration_s} <small>s</small></dd></div>
          <div><dt>终端数</dt><dd>{run.terminal_count} <small>UE</small></dd></div>
          <div><dt>随机种子</dt><dd>{run.seed}</dd></div>
          <div><dt>轨道数据集</dt><dd className="wf-dataset">{datasetLabel(catalog, run.orbit_dataset_id)}</dd></div>
        </dl>
      </Tile>
      <Tile>
        <ContextInfo label="执行计时说明" heading={<p className="kicker">执行记录</p>}>运行墙钟记录任务实际耗时，规划计算按策略逐次计时。</ContextInfo>
        <dl className="wf-facts"><div><dt>运行墙钟</dt><dd>{run.wall_time_s == null ? '未记录' : <>{run.wall_time_s.toLocaleString('zh-CN', { maximumFractionDigits: 3 })} <small>s</small></>}</dd></div></dl>
      </Tile>
    </div>
    <p className="wf-run-policies"><strong>对照策略</strong> {run.policy_ids.map(p => policyLabel(catalog, p)).join('、')}</p>
    {query.error && <ErrorBox error={query.error} retry={() => void query.refetch()}/>}{cancel.error && <ErrorBox error={cancel.error}/>}
    {active && <section className="wf-progress" aria-labelledby="progress-title">
      <p className="kicker">任务队列</p><h2 id="progress-title">{run.status === 'queued' ? '等待执行' : '运行进度'}</h2>
      {run.status === 'running' && (!progress ? <Loading>工作进程已启动，等候首次进度上报。</Loading>
        : <div className="wf-progress-grid">
          <RunProgress id="policy-progress" label="已完成策略" value={progress.completed_policies} max={progress.total_policies}/>
          <RunProgress id="tick-progress" label={`当前策略微步${progress.policy_id ? ` · ${policyLabel(catalog, progress.policy_id)}` : ''}`} value={progress.tick} max={progress.total_ticks}/>
        </div>)}
      {cancel.isSuccess && <p role="status">取消请求已接受，等待执行器结束。</p>}
    </section>}
    {run.status === 'cancelled' && <section className="empty-block"><h2>任务已取消</h2><Link to="/experiments/new">新建实验 →</Link></section>}
    {run.status === 'failed' && <section className="error-box" role="alert"><div><h2>任务失败</h2><p>{run.error ?? '未提供进一步错误信息。'}</p><Link to="/experiments/new">返回实验配置 →</Link></div></section>}
    {run.status === 'incomplete' && <InlineNotification kind="warning-alt" lowContrast hideCloseButton statusIconDescription="警告" title="结果不完整" subtitle="仅显示已发布的策略结果。"/>}
    {published && <Suspense fallback={<Loading>正在载入结果查看器…</Loading>}><RunResults run={run} catalog={catalog}/></Suspense>}
  </>;
}
