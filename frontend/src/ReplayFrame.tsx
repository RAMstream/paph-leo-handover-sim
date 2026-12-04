import { memo, useState } from 'react'
import { Select } from '@carbon/react'
import { ResultChart, chartBase } from './ResultChart'
import { ReplayTopology } from './ReplayTopology'
import { measure, numeric, type Bucket, type Frame, type Route } from './resultData'

function PathNodes({path, pending}: {path: Route | null; pending?: boolean}) {
  if (!path) return <span className="rs-no-path">{pending ? '无待确认路径' : '未接入'}</span>
  return <span className={`rs-path ${pending ? 'rs-pending' : ''}`}><span>{path.sat_id}</span><span aria-label="经由">→</span><span>{path.gateway_id}</span></span>
}
export function ReplayFrame({frame, site}: {frame: Frame; site: string}) {
  const candidates = site ? frame.candidates.filter(c => c.site_id === site) : frame.candidates
  const hasSlant = candidates.some(c => c.slant_range_km != null)
  return <>
    <section className="rs-section"><h3>关联拓扑 · 已记录帧 <span className="rs-quantity">{measure(frame.time_s)} s</span></h3>
      <ReplayTopology terminals={frame.terminals}/>
      {!frame.terminals.length ? <p>此帧无匹配终端。</p> : <div className="rs-table-wrap rs-scroll-y"><table className="cds--data-table cds--data-table--sm" ><thead><tr><th>站点 / 终端</th><th>当前路径</th><th>待确认路径</th><th>确认时刻（s）</th><th>段末队列（bit）</th></tr></thead><tbody>{frame.terminals.map(t=><tr key={t.id}><th scope="row">{t.site_id} / {t.id}</th><td><PathNodes path={t.active}/></td><td><PathNodes path={t.pending} pending/></td><td>{measure(t.confirm_at_s)}</td><td>{measure(t.queue_bits)}</td></tr>)}</tbody></table></div>}
    </section>
    <section className="rs-section"><h3>共享容量账本 · 全部终端</h3>
      <div className="rs-ledgers">{(['satellites','gateways'] as const).map(k => {
        const sat = k === 'satellites'; const data = sat ? frame.satellites.map(s=>[s.id,s.used_s,s.reserved_s,s.budget_s] as const) : frame.gateways.map(g=>[g.id,g.used_bits,g.reserved_bits,g.budget_bits] as const)
        return <div className="rs-table-wrap rs-scroll-y" key={k}><table className="cds--data-table cds--data-table--sm" ><caption>{sat ? '卫星接入 airtime（s）' : '网关馈电（bit）'}</caption><thead><tr><th>资源 ID</th><th>已用</th><th>预留</th><th>预算</th></tr></thead><tbody>{data.map(([id,used,reserved,budget])=><tr key={id}><th scope="row">{id}</th><td>{measure(used)}</td><td>{measure(reserved)}</td><td>{measure(budget)}</td></tr>)}</tbody></table>{!data.length && <p>此帧未记录该资源。</p>}</div>
      })}</div></section>
    <details className="rs-details" open><summary>候选几何 · 可见卫星</summary>
      {!candidates.length ? <p>当前帧没有记录到可见候选。</p> : <div className="rs-table-wrap rs-scroll-y"><table className="cds--data-table cds--data-table--sm" ><thead><tr><th>站点</th><th>卫星</th><th>仰角（°）</th><th>窗口内剩余可见（s）</th>{hasSlant && <th>斜距（km）</th>}</tr></thead><tbody>{candidates.map(c=><tr key={`${c.site_id}:${c.sat_id}`}><th scope="row">{c.site_id}</th><td>{c.sat_id}</td><td>{measure(c.elevation_deg)}</td><td>{measure(c.remaining_visible_s)}</td>{hasSlant && <td>{measure(c.slant_range_km)}</td>}</tr>)}</tbody></table></div>}</details>
  </>
}
const curves = {queue_bits: ['段末队列','kbit',.001], goodput_bps: ['有效吞吐','Mbit/s',1e-6], outage: ['存在中断','0 / 1',1], sat_util: ['卫星峰值占用','%',100], gateway_util: ['网关峰值占用','%',100]} as const
export const Timeline = memo(function Timeline({buckets}: {buckets: Bucket[]}) {
  const [metric, setMetric] = useState<keyof typeof curves>('queue_bits')
  const [label, unit, scale] = curves[metric]
  const marked = buckets.filter(b => Object.keys(b.markers).some(k => k !== 'resource_interval'))
  return <><div className="rs-chart-filter"><Select id="timeline-metric" size="sm" labelText="时间轴指标" value={metric} onChange={e=>setMetric(e.target.value as keyof typeof curves)}>{Object.entries(curves).map(([k,[name]])=><option key={k} value={k}>{name}</option>)}</Select></div>
    {!buckets.length ? <p>此窗口没有已保存的采样。</p> : <><ResultChart title={`${label}时间轴，以模拟秒分桶，单位 ${unit}`} option={{...chartBase,
      xAxis: {type:'value', name:'模拟秒', nameLocation:'middle', nameGap:27, min:buckets[0].start_s, max:buckets[buckets.length-1].end_s},
      yAxis: {type:'value', name:unit}, grid:{...chartBase.grid, bottom:35},
      series: [...[0,1].map(j=>({name:j?'桶内最大':'桶内最小', type:'line', showSymbol:false,
        data:buckets.flatMap(b=>{const v=numeric(b[metric]?.[j],scale);return [[b.start_s,v],[b.end_s,v]]}), lineStyle:{type:j?'solid':'dashed'}, itemStyle:{color:j?'#58d9f9':'#7cffb2'}})),
        {type:'scatter',name:'事件桶',symbol:'diamond',symbolSize:8,itemStyle:{color:'#fddd60'},data:marked.map(b=>[b.start_s,numeric(b[metric]?.[1],scale)])}],
    }}/><details className="rs-details"><summary>分桶数值与事件标记（{marked.length} 个含非资源段事件的桶）</summary><div className="rs-table-wrap rs-scroll-y"><table className="cds--data-table cds--data-table--sm" ><thead><tr><th>模拟区间（s）</th><th>最小（{unit}）</th><th>最大（{unit}）</th><th>事件标记 / 次数</th></tr></thead><tbody>{buckets.map(b=><tr key={b.start_s}><th scope="row">{measure(b.start_s)} – {measure(b.end_s)}</th><td>{measure(b[metric]?.[0],scale)}</td><td>{measure(b[metric]?.[1],scale)}</td><td>{Object.entries(b.markers).map(([k,n])=>`${k} × ${n}`).join('；') || '无'}</td></tr>)}</tbody></table></div></details></>}
  </>
})
