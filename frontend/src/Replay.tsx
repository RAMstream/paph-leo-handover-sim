import { useCallback, useEffect, useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Button, Layer, Select, Tag } from '@carbon/react'
import { Filter, Pause, Play } from '@carbon/icons-react'
import { get, type Catalog, type RunItem } from './client'
import { ContextInfo } from './common'
import { QueryNotice } from './ResultControls'
import { ReplayFrame, Timeline } from './ReplayFrame'
import { ReplayEvents } from './ReplayEvents'
import { measure, policyLabel, type Summary, type Trace } from './resultData'

const WINDOW_S = 30
const MAX_BUCKETS = 90
function traceUrl(base: string, policy: string, terminal: string, lo: number, hi: number, points: number, at: number) {
  const params = new URLSearchParams({policy_id:policy, from_s:String(lo), to_s:String(hi), at_s:String(at), max_points:String(points)})
  if (terminal) params.set('terminal_id', terminal)
  return `${base}/trace?${params}`
}
function ReplayClock({base, duration, policy, terminal, site, time, seek, playing, setPlaying, speed}: {base:string; duration:number; policy:string; terminal:string; site:string; time:number; seek:(t:number)=>void; playing:boolean; setPlaying:(v:boolean)=>void; speed:number}) {
  const [at,setAt] = useState(time)
  // Slider input can fire at display refresh rate. Commit only the final seek of
  // a burst; never launch uncapped requests for intermediate slider positions.
  useEffect(()=>{ const timer=window.setTimeout(()=>setAt(time), playing ? 0 : 120); return ()=>window.clearTimeout(timer) },[time,playing])
  const lastWindow = Math.max(0, Math.ceil(duration / WINDOW_S) - 1)
  const lo = Math.min(lastWindow, Math.floor(at / WINDOW_S)) * WINDOW_S
  const end = Math.min(duration, lo + WINDOW_S)
  const bucketUrl = traceUrl(base, policy, terminal, lo, end, MAX_BUCKETS, lo)
  const start = Math.min(at,Math.max(0,duration-.25))
  const frameUrl = traceUrl(base, policy, terminal, start, Math.min(duration,start+.25), 1, at)
  const buckets = useQuery({queryKey:['replay-envelope',bucketUrl], queryFn:({signal})=>get<Trace>(bucketUrl,signal), staleTime:Infinity})
  // This component is keyed by selection. During a seek ONLY the preceding frame
  // for that same run/policy/UE can remain visible, labelled with its own time.
  const point = useQuery({queryKey:['replay-frame',frameUrl], enabled:at!==lo, queryFn:({signal})=>get<Trace>(frameUrl,signal), staleTime:Infinity, gcTime:0, placeholderData:keepPreviousData})
  const frame = at === lo ? buckets : point
  useEffect(()=>{
    if (!playing) return
    if (time >= duration || frame.isError) {setPlaying(false);return}
    if (at !== time || !frame.data || frame.isPlaceholderData || frame.isFetching) return
    const timer = window.setTimeout(()=>seek(Math.min(duration,time+.5*speed)),500)
    return ()=>window.clearTimeout(timer)
  },[playing,time,duration,frame.data,frame.isFetching,frame.isError,frame.isPlaceholderData,at,speed,seek,setPlaying])
  return <>
    <div className="rs-frame-status"><span>定位时刻 <strong>{measure(time)} s</strong>{frame.data && ` · 当前显示帧 ${measure(frame.data.frame.time_s)} s`}</span>{(time !== at || frame.isFetching) && <span>正在读取定位帧</span>}</div>
    {frame.data && !frame.isError ? <ReplayFrame frame={frame.data.frame} site={site}/> : <QueryNotice error={frame.error} retry={()=>void frame.refetch()}/>}
    <section className="rs-section"><ContextInfo label="回放时间轴统计口径" heading={<h3>队列与容量时间轴</h3>}>
      各桶保留最小值、最大值与事件。队列、吞吐和中断按所选终端统计，容量曲线显示共享资源的峰值占用。
    </ContextInfo><div className="rs-pager"><Button kind="ghost" size="sm" disabled={lo === 0} onClick={()=>{setPlaying(false);seek(Math.max(0,lo-WINDOW_S))}}>上一时间窗</Button><span>{measure(lo)} – {measure(end)} s · 最多 {MAX_BUCKETS} 桶</span><Button kind="ghost" size="sm" disabled={end>=duration} onClick={()=>{setPlaying(false);seek(end)}}>下一时间窗</Button></div>
      {buckets.data ? <Timeline buckets={buckets.data.buckets}/> : <QueryNotice error={buckets.error} retry={()=>void buckets.refetch()}/>}
    </section>
  </>
}
export function Replay({run,summary,catalog,policies}: {run:RunItem; summary:Summary; catalog:Catalog; policies:string[]}) {
  const [policy,setPolicy] = useState(policies.includes('risk_aware_mpc') ? 'risk_aware_mpc' : policies[0])
  const [site,setSite] = useState('')
  const [terminal,setTerminal] = useState('')
  const [time,setTime] = useState(0)
  const [speed,setSpeed] = useState(1)
  const [playing,setPlaying] = useState(false)
  const jump = useCallback((t:number)=>{setPlaying(false);setTime(t)},[])
  const terminals = site ? summary.terminals.filter(t=>t.site_id===site) : summary.terminals
  const base = `/runs/${encodeURIComponent(run.run_id)}`
  return <section className="rs-replay" aria-labelledby="replay-heading">
    <header className="rs-section-head"><div className="rs-title-row"><h2 id="replay-heading">切换回放</h2><Tag type="cool-gray" size="sm">已保存回放</Tag></div></header>
    <section className="rs-filter-bar" aria-label="回放筛选"><ContextInfo label="观测对象选择说明" heading={<h3><Filter size={16} aria-hidden="true"/>观测对象</h3>}>选择站点时先显示该站第一个终端，可在终端列表中切换。</ContextInfo>
      <Layer className="rs-filter-fields"><Select id="replay-policy" size="sm" labelText="回放策略" value={policy} onChange={e=>{setPlaying(false);setPolicy(e.target.value)}}>{policies.map(id=><option key={id} value={id}>{policyLabel(catalog,id)}</option>)}</Select>
      <Select id="replay-site" size="sm" labelText="回放站点" value={site} onChange={e=>{setPlaying(false);const s=e.target.value;setSite(s);setTerminal(s ? (summary.terminals.find(t=>t.site_id===s)?.id ?? '') : '')}}><option value="">全部站点</option>{[...new Set(summary.terminals.map(t=>t.site_id))].map(s=><option key={s}>{s}</option>)}</Select>
      <Select id="replay-ue" size="sm" labelText="回放终端（UE）" value={terminal} onChange={e=>{setPlaying(false);setTerminal(e.target.value)}}>{!site && <option value="">全部终端</option>}{terminals.map(t=><option key={t.id} value={t.id}>{t.id}</option>)}</Select></Layer>
    </section>
    <div className="rs-replay-grid"><aside className="rs-controls" aria-label="回放筛选与事件">
      <ReplayEvents key={`events:${policy}:${terminal}`} base={base} policy={policy} terminal={terminal} jump={jump}/>
    </aside>
    <section className="rs-observation" aria-label="记录帧观察区">
      <div className="rs-inspector-bar"><strong>记录帧检查器</strong><span>{policyLabel(catalog,policy)} · {terminal || '全部终端'}</span></div>
      <ReplayClock key={`${policy}:${terminal}`} base={base} duration={run.duration_s} policy={policy} terminal={terminal} site={summary.terminals.find(t=>t.id===terminal)?.site_id ?? site} time={time} seek={setTime} speed={speed} playing={playing} setPlaying={setPlaying}/>
    </section></div>
    <div className="rs-transport" role="group" aria-label="回放时间控制"><Button size="md" renderIcon={playing ? Pause : Play} onClick={()=>{if(!playing && time>=run.duration_s)setTime(0);setPlaying(!playing)}}>{playing?'暂停':'播放'}</Button><Select id="replay-speed" size="sm" labelText="播放倍速" value={speed} onChange={e=>setSpeed(Number(e.target.value))}>{[.5,1,4].map(s=><option key={s} value={s}>{s}×</option>)}</Select>
      <label className="rs-slider">模拟时间（s）<input type="range" min={0} max={run.duration_s} step="any" value={time} aria-valuetext={`${measure(time)} 秒`} onChange={e=>jump(Number(e.target.value))} onKeyDown={e=>{
        const step = ({ArrowRight: .5, ArrowUp: .5, ArrowLeft: -.5, ArrowDown: -.5} as Record<string, number>)[e.key]
        if (step !== undefined) { e.preventDefault(); jump(Math.max(0, Math.min(run.duration_s, time + step))) }
      }}/></label>
      <output>{measure(time)} / {measure(run.duration_s)} s</output></div>
  </section>
}
