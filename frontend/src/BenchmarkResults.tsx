import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Button, Select, Tag } from '@carbon/react'
import { ArrowLeft, ArrowDown } from '@carbon/icons-react'
import { Link, useParams } from 'react-router-dom'
import { get, type Catalog } from './client'
import { ContextInfo } from './common'
import { Exports, QueryNotice } from './ResultControls'
import { interval, measure, metricLabels, missing, percent, policyLabel, selectRows, selectStats, statusText, type CaseRow, type ComparisonReport, type ScaleReport } from './resultData'

const terms = {absolute_ci_upper:'绝对差 CI 上界',absolute_ci_lower:'绝对差 CI 下界',relative_ci_lower:'相对差 CI 下界',relative_ci_upper:'相对差 CI 上界',pooled_decision_p95:'合并决策时长 p95'} as Record<string,string>
function Gates({report, complete, catalog}: {report:ComparisonReport; complete:boolean; catalog:Catalog}) {
  const {gates:g} = report
  const valid = report.profile === 'paper' && complete && g.registered_design_matches === true
  const conclusion = report.profile !== 'paper' ? '不适用' : !valid ? '不可判定' : statusText(g.status)
  return <section className="rs-section"><h2>预注册判据</h2><p><strong>总体结论：{conclusion}</strong> · 验证集选定基线：{report.strongest_baseline ? policyLabel(catalog,report.strongest_baseline) : missing}</p>
    <p>适用范围：完整且与预注册设计匹配的 paper 集，按场景等权判定。</p>
    <div className="rs-table-wrap"><table className="cds--data-table cds--data-table--sm" ><thead><tr><th>指标</th><th>统计量</th><th>条件（原始单位）</th><th>已记录值</th><th>判定</th></tr></thead><tbody>{Object.entries(g.criteria).map(([key,c])=><tr key={key}><th scope="row">{metricLabels[key] ?? key}</th><td>{terms[c.statistic] ?? c.statistic}</td><td>{c.operator} {measure(c.threshold)}</td><td>{measure(c.value)}</td><td>{valid ? statusText(c.status) : conclusion}</td></tr>)}</tbody></table></div>
    <p>规划 p95：{measure(g.planning_p95_s, 1, ' s')}（{measure(g.planning_decision_count)} 次决策） · 关键连续性改善：{!valid || g.critical_continuity_improved == null ? '不可判定' : g.critical_continuity_improved ? '满足严格改善条件' : '未证实'}</p>
  </section>
}
function CaseRows({rows, report, catalog}: {rows:CaseRow[];report:ComparisonReport;catalog:Catalog}) {
  const [page,setPage] = useState(0)
  const size=16, last = Math.max(0,Math.ceil(rows.length/size)-1), shown = Math.min(page,last)
  const cases = new Map(report.benchmark.cases.map(c=>[c.case_id,c]))
  return <section className="rs-section"><ContextInfo label="求解触限统计口径" heading={<h2>策略与实例明细</h2>}>
    一次决策中，任一阶段达到节点数或时间上限就计一次触限。
  </ContextInfo>
    {rows.length === 0 ? <p>没有符合筛选的实例。</p> : <div className="rs-table-wrap"><table className="cds--data-table cds--data-table--sm" ><thead><tr><th>实例 / 运行</th><th>策略 / 变体</th><th>UE / seed</th><th>策略状态</th><th>关键损失</th><th>满足率 p10</th><th>计时状态</th><th>触限 / 回退（次）</th></tr></thead><tbody>{rows.slice(shown*size,(shown+1)*size).map(r=>{const c=cases.get(r.case_id);return <tr key={`${r.case_id}:${r.policy_id}`}><th scope="row">{c?.run_id ? <Link to={`/runs/${encodeURIComponent(c.run_id)}`}>{r.case_id}</Link> : r.case_id}<small>{r.scenario_id ?? missing} · {c?.status ? statusText(c.status) : '未收录运行'}</small></th><td>{policyLabel(catalog,r.policy_id)}<small>{r.variant}</small></td><td>{measure(r.terminal_count)} / {measure(r.seed)}</td><td>{statusText(r.status)}{r.error && <small>{r.error}</small>}</td><td>{percent(r.critical_loss)}</td><td>{percent(r.p10_satisfaction)}</td><td>{statusText(r.timing_status)}</td><td>{measure(r.solver_limit_count)} / {measure(r.solver_fallback_count)}</td></tr>})}</tbody></table></div>}
    <div className="rs-pager"><Button kind="ghost" size="sm" disabled={shown===0} onClick={()=>setPage(shown-1)}>上一页明细</Button><span>{shown+1} / {last+1} · 共 {rows.length} 条</span><Button kind="ghost" size="sm" disabled={shown>=last} onClick={()=>setPage(shown+1)}>下一页明细</Button></div>
  </section>
}
function Comparisons({report,catalog}: {report:ComparisonReport;catalog:Catalog}) {
  const [scenario,setScenario] = useState(''), [size,setSize] = useState(''), [metric,setMetric] = useState('p10_satisfaction')
  const scenarios = [...new Set(report.rows.map(r=>r.scenario_id).filter((id):id is string=>id!=null))].sort()
  const sizes = [...new Set(report.rows.map(r=>r.terminal_count).filter((u):u is number=>u!=null))].sort((a,b)=>a-b)
  const metrics = [...new Set(report.statistics.map(s=>s.metric))]
  const rows = selectRows(report.rows,scenario,size)
  const stats = selectStats(report.statistics,report.rows,scenario,size,metric)
  const complete = report.benchmark.status === 'succeeded' && report.status === 'succeeded'
  const ciLabel = `${percent(report.bootstrap.confidence)} CI`
  return <>
    {!complete && <p role="status" className="rs-warning">基准结果不完整。</p>}
    <section className="rs-evidence-strip" aria-label="完整集记录"><p>完整集记录</p><dl>{([['失败实例',report.failures.cases],['失败策略',report.failures.policies],['计时失败',report.failures.timings],['未执行计时',report.failures.timings_not_run]] as const).map(([label,value])=><div key={label}><dt>{label}</dt><dd>{measure(value)}</dd></div>)}</dl></section>
    <section className="rs-section"><ContextInfo label="配对统计方法与指标定义" heading={<h2>配对差与置信区间</h2>}>
      <p>绝对差为比较策略减对照；相对差为均值差除以对照均值，对照均值为零时未定义。按外生种子块重采样 {measure(report.bootstrap.resamples)} 次，统计种子为 {report.bootstrap.seed}。总体先在各个种子内对场景等权平均。</p>
      <p>满足率为终端交付量除以生成量。p10 为有需求终端满足率的线性第 10 百分位，Jain 指数衡量这些终端之间的公平性。关键损失统计已丢弃的关键 bit，待交付量单列。有效吞吐按模拟评分秒数计算，单向时延按已交付 bit 加权。未服务时长取中断区间并集，部分服务不足时长单列，分原因时长可重叠。</p>
    </ContextInfo>
      <p>筛选范围：配对统计与实例明细。总体判据使用完整集。</p>
      <div className="rs-toolbar">
      <Select id="benchmark-scenario" size="sm" labelText="基准场景" value={scenario} onChange={e=>setScenario(e.target.value)}><option value="">全部场景（等权总体）</option>{scenarios.map(id=><option key={id} value={id}>{catalog.scenarios.find(s=>s.id===id)?.label ?? id}</option>)}</Select>
      <Select id="benchmark-size" size="sm" labelText="终端规模" value={size} onChange={e=>setSize(e.target.value)}><option value="">全部规模</option>{sizes.map(u=><option key={u} value={u}>{u} UE</option>)}</Select>
      <Select id="benchmark-metric" size="sm" labelText="配对指标" value={metric} onChange={e=>setMetric(e.target.value)}>{metrics.map(m=><option key={m} value={m}>{metricLabels[m] ?? m}</option>)}</Select></div>
      {!stats.length ? <p role="status">此筛选没有已发布的配对区间。</p> : <div className="rs-table-wrap"><table className="cds--data-table cds--data-table--sm">
        <caption>{metricLabels[metric] ?? metric} · {scenario ? `${scenario}（场景内探索）` : '场景等权总体'} · {ciLabel}</caption>
        <thead><tr><th>比较策略 − 对照</th><th>配对种子 n / 预期</th><th>绝对差</th><th>绝对差 {ciLabel}</th><th>相对差</th><th>相对差 {ciLabel}</th><th>失败块 / 失败案例对</th><th>未定义块</th></tr></thead>
        <tbody>{stats.map(s=><tr key={`${s.variant}:${s.policy_id}:${s.baseline_variant}:${s.baseline_id}`}><th scope="row">{policyLabel(catalog,s.policy_id)} − {policyLabel(catalog,s.baseline_id)}<small>{s.variant} − {s.baseline_variant}</small></th><td>{measure(s.n)} / {measure(s.expected_n)}</td><td>{measure(s.absolute_diff)}</td><td>{interval(s.absolute_ci)}</td><td>{percent(s.relative_diff)}</td><td>{interval(s.relative_ci,100,'%')}</td><td>{measure(s.failed_pairs)} / {measure(s.failed_case_pairs)}</td><td>{measure(s.undefined_pairs)}</td></tr>)}</tbody></table></div>}
    </section>
    <Gates report={report} complete={complete} catalog={catalog}/><CaseRows key={`${scenario}:${size}`} rows={rows} report={report} catalog={catalog}/>
  </>
}
const phaseLabels:Record<string,string> = {prediction_ms:'预测',path_generation_ms:'候选路径生成',solve_ms:'主问题求解',admission_schedule_ms:'准入与调度',decision_ms:'整次决策'}
function Scaling({report,catalog}:{report:ScaleReport;catalog:Catalog}) {
  const [size,setSize] = useState('')
  const configs = report.configs.filter(c=>!size || c.U===Number(size))
  return <section className="rs-section"><h2>冻结快照的计算开销</h2><p>{policyLabel(catalog,report.policy_id)} · 场景 {report.profile.scenario_id} · 每点预热 {measure(report.profile.warmup)} 次，采样 {measure(report.profile.samples)} 次</p>
    <div className="rs-chart-filter"><Select id="benchmark-scale-size" size="sm" labelText="终端规模" value={size} onChange={e=>setSize(e.target.value)}><option value="">全部规模</option>{[...new Set(report.configs.map(c=>c.U))].sort((a,b)=>a-b).map(u=><option key={u} value={u}>{u} UE</option>)}</Select></div>
    <div className="rs-table-wrap"><table className="cds--data-table cds--data-table--sm" ><caption>决策阶段计算墙钟（ms）</caption><thead><tr><th>U / H / K</th><th>阶段</th><th>样本 n</th><th>中位数</th><th>p95</th><th>p99</th><th>最大</th></tr></thead><tbody>{configs.flatMap(c=>Object.entries(c.phases_ms).map(([k,p])=><tr key={`${c.config_id}:${k}`}><th scope="row">{c.U} / {c.H} / {c.K}</th><td>{phaseLabels[k] ?? k}</td><td>{measure(p.n)}</td><td>{measure(p.median)}</td><td>{measure(p.p95)}</td><td>{measure(p.p99)}</td><td>{measure(p.max)}</td></tr>))}</tbody></table></div>
    <div className="rs-table-wrap"><table className="cds--data-table cds--data-table--sm" ><caption>独立子进程 RSS（KiB）</caption><thead><tr><th>配置</th><th>活跃 UE</th><th>载入后基线</th><th>决策峰值</th><th>增量</th></tr></thead><tbody>{configs.map(c=><tr key={c.config_id}><th scope="row">{c.config_id}</th><td>{measure(c.active_ues)}</td><td>{measure(c.memory.baseline_rss_kib)}</td><td>{measure(c.memory.peak_rss_kib)}</td><td>{measure(c.memory.incremental_peak_kib)}</td></tr>)}</tbody></table></div>
    <p>预计算：{measure(report.precomputation_ms, 1, ' ms')} · 样本文件写入：{measure(report.sample_file_write_ms, 1, ' ms')}</p></section>
}
export function BenchmarkPage({catalog}: {catalog:Catalog}) {
  const {id=''} = useParams()
  const query = useQuery({queryKey:['benchmark-summary',id],queryFn:({signal})=>get<ComparisonReport | ScaleReport>(`/benchmarks/${encodeURIComponent(id)}/summary`,signal), staleTime:Infinity})
  if (!query.data) return <QueryNotice error={query.error} retry={()=>void query.refetch()}/>
  const report = query.data, meta=report.benchmark
  return <div className="rs-root rs-benchmark"><header className="rs-page-head">
    <Link className="rs-back" to="/"><ArrowLeft size={16} aria-hidden="true"/>返回研究概览</Link>
    <div className="rs-section-bar"><div><div className="rs-title-row"><h1>Benchmark · {meta.profile}</h1><Tag size="sm" type={meta.status === 'succeeded' ? 'green' : 'gray'}>清单状态：{statusText(meta.status)}</Tag>{meta.profile === 'smoke' && <Tag size="sm" type="gray">仅功能验证</Tag>}</div>
      <p><code>{meta.benchmark_id}</code>{'configs' in report ? '' : ` · 收录实例 ${meta.case_count} / 预期 ${meta.expected_case_count}`}</p></div>
      <Button as="a" href="#published-exports" size="sm" kind="tertiary" renderIcon={ArrowDown}>查看导出文件</Button></div>
  </header>
    {'configs' in report ? <>{meta.status!=='succeeded' && <p className="rs-warning">此计算实验不完整（{meta.status}）。</p>}<Scaling key={id} report={report} catalog={catalog}/></> : <Comparisons key={id} report={report} catalog={catalog}/>}
    <Exports kind="benchmarks" id={meta.benchmark_id} keys={meta.artifacts}/></div>
}
