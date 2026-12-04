import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Select, Tabs, TabList, Tab, TabPanels, TabPanel } from '@carbon/react'
import { Link } from 'react-router-dom'
import { get, type Catalog, type RunItem } from './client'
import { ContextInfo } from './common'
import { ComparisonChart } from './ResultChart'
import { Exports, QueryNotice } from './ResultControls'
import { measure, numeric, percent, policyLabel, policyColor, type Summary, type PolicyMetrics } from './resultData'
import { Replay } from './Replay'
import './results.css'
export { BenchmarkPage } from './BenchmarkResults'

const comparisons = {
  critical_loss: ['关键损失', '%', 100], critical_unserved_ue_time_ratio: ['关键未服务 UE-time', '%', 100],
  goodput_bps: ['有效吞吐', 'Mbit/s', 1e-6], jain: ['Jain 公平指数', '指数', 1],
  p10_satisfaction: ['UE 满足率 p10', '%', 100], p95_one_way_delay_ms: ['单向时延 p95', 'ms', 1],
} as const
const axes = {terminal: '每 UE 满足率', satellite: '卫星占用率', gateway: '网关占用率'} as const
function Overview({run, summary, catalog, successes}: {run: RunItem; summary: Summary; catalog: Catalog; successes: [string, PolicyMetrics][]}) {
  const [metric, setMetric] = useState<keyof typeof comparisons>('critical_loss')
  const [axis, setAxis] = useState<keyof typeof axes>('terminal')
  const [name, unit, scale] = comparisons[metric]
  const labels = axis === 'terminal' ? summary.axes.terminal_ids : axis === 'satellite' ? summary.axes.sat_ids : summary.axes.gateway_ids
  const series = successes.map(([id, m]) => {
    const values = axis === 'terminal' ? Object.fromEntries(m.terminals.map(t => [t.id, t.satisfaction])) : (axis === 'satellite' ? m.satellite_utilization : m.gateway_utilization)
    return {id, name: policyLabel(catalog, id), color: policyColor(catalog, id), data: labels.map(l => numeric(values[l], 100))}
  })
  return <>
    <section className="rs-section"><ContextInfo label="服务指标定义" heading={<h2>服务指标</h2>}>
      关键损失是丢弃的关键 bit 占生成量的比例。关键未服务 UE-time 是有关键需求且交付率为零的终端时间占比。
      有效吞吐按模拟评分秒数计算；单向时延按已交付 bit 加权。
      Jain 指数与满足率 p10 均基于有需求终端的交付量与生成量之比；所有交付量均为零时，Jain 指数未定义。
    </ContextInfo>
      <div className="rs-table-wrap"><table className="cds--data-table cds--data-table--sm" ><thead><tr><th>策略</th><th>关键损失</th><th>关键未服务 UE-time</th><th>有效吞吐（Mbit/s）</th><th>Jain 公平指数</th><th>关键待交付</th><th>单向时延 p95（ms）</th></tr></thead><tbody>{successes.map(([id, m]) => <tr key={id}><th scope="row"><span className="rs-dot" style={{backgroundColor:policyColor(catalog,id)}}/>{policyLabel(catalog,id)}</th><td>{percent(m.critical_loss)}</td><td>{percent(m.critical_unserved_ue_time_ratio)}</td><td>{measure(m.goodput_bps, 1e-6)}</td><td>{measure(m.jain)}</td><td>{percent(m.critical_pending_ratio)}</td><td>{measure(m.p95_one_way_delay_ms)}</td></tr>)}</tbody></table></div>
    </section>
    <div className="rs-charts-grid"><section className="rs-section"><div className="rs-section-bar"><h2>策略配对比较</h2><Select id="comparison-metric" size="sm" labelText="比较指标" value={metric} onChange={e => setMetric(e.target.value as keyof typeof comparisons)}>{Object.entries(comparisons).map(([k,[label]]) => <option key={k} value={k}>{label}</option>)}</Select></div>
      <ComparisonChart title={name} labels={[name]} axis={unit} series={successes.map(([id,m])=>({id, name:policyLabel(catalog,id), color:policyColor(catalog,id), data:[numeric(m[metric], scale)]}))}/></section>
      <section className="rs-section"><div className="rs-section-bar"><ContextInfo label="终端与共享资源统计口径" heading={<h2>终端与共享资源</h2>}>
        满足率按终端计算。占用率按评分区间累计的已用量与预留量之和除以可用预算计算；零预算时未定义。
      </ContextInfo><Select id="resource-axis" size="sm" labelText="分布视图" value={axis} onChange={e=>setAxis(e.target.value as keyof typeof axes)}>{Object.entries(axes).map(([k,v])=><option key={k} value={k}>{v}</option>)}</Select></div>
      <ComparisonChart title={axes[axis]} axis="%" labels={labels} series={series}/></section></div>
    <section className="rs-section"><h2>时间与执行记录</h2><p>模拟时长 <strong>{measure(run.duration_s, 1, ' s')}</strong> · 运行墙钟 <strong>{measure(run.wall_time_s, 1, ' s')}</strong></p>
      <div className="rs-table-wrap"><table className="cds--data-table cds--data-table--sm" ><thead><tr><th>策略</th><th>规划 p95（s）</th><th>确认失败（次）</th><th>容量拒绝（次）</th><th>求解触限（次）</th><th>求解回退（次）</th></tr></thead><tbody>{successes.map(([id,m])=><tr key={id}><th scope="row">{policyLabel(catalog,id)}</th><td>{measure(m.planning_p95_s)}</td><td>{measure(m.confirmation_failure_count)}</td><td>{measure(m.capacity_rejection_count)}</td><td>{measure(m.solver_limit_count)}</td><td>{measure(m.solver_fallback_count)}</td></tr>)}</tbody></table></div></section>
    <details className="rs-details"><summary>复现指纹</summary><p>代码 SHA-256：<code>{summary.code_hash}</code></p><p>校准 SHA-256：<code>{summary.calibration_hash ?? '未定义'}</code></p></details>
  </>
}
function Published({run, summary, catalog}: {run: RunItem; summary: Summary; catalog: Catalog}) {
  const [index,setIndex] = useState(0)
  const successes: [string, PolicyMetrics][] = []
  const failures: [string, string][] = []
  for (const id of run.policy_ids) {
    const p = summary.policies[id]
    if (p?.status === 'succeeded') successes.push([id, p.metrics]); else failures.push([id, p?.error ?? '没有已发布的结果'])
  }
  return <div className="rs-root">
    {failures.map(([id,e])=><p className="rs-warning" key={id}>{policyLabel(catalog,id)}：{e}</p>)}
    <Tabs selectedIndex={index} onChange={({selectedIndex}) => setIndex(selectedIndex)}>
      <TabList aria-label="运行结果视图" activation="automatic"><Tab>指标概览</Tab><Tab>切换回放</Tab><Tab>数据导出</Tab></TabList>
      <TabPanels>
        <TabPanel>{index === 0 && (successes.length ? <Overview run={run} summary={summary} successes={successes} catalog={catalog}/> : <p className="rs-note">没有成功策略可供比较。</p>)}</TabPanel>
        <TabPanel>{index === 1 && (successes.length ? <Replay run={run} summary={summary} catalog={catalog} policies={successes.map(([id])=>id)}/> : <p className="rs-note">没有可回放的已保存轨迹。</p>)}</TabPanel>
        <TabPanel>{index === 2 && <Exports kind="runs" id={run.run_id} keys={summary.artifacts}/>}</TabPanel>
      </TabPanels>
    </Tabs>{run.benchmark_id && <p><Link to={`/benchmarks/${encodeURIComponent(run.benchmark_id)}`}>查看所属 benchmark</Link></p>}
  </div>
}
export function RunResults({run, catalog}: {run: RunItem; catalog: Catalog}) {
  const published = run.status === 'succeeded' || run.status === 'incomplete'
  const query = useQuery({queryKey:['run-summary',run.run_id], enabled: published, queryFn:({signal})=>get<Summary>(`/runs/${encodeURIComponent(run.run_id)}/summary`,signal), staleTime:Infinity})
  if (!published) return null
  return query.data ? <Published key={run.run_id} run={run} summary={query.data} catalog={catalog}/> : <QueryNotice error={query.error} retry={()=>void query.refetch()}/>
}
