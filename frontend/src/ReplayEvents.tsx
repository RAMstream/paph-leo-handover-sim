import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Button, Select } from '@carbon/react'
import { Search } from '@carbon/icons-react'
import { get } from './client'
import { QueryNotice } from './ResultControls'
import { measure, type EventPage, type Route, type TraceEvent } from './resultData'

const labels: Record<string,string> = {prepare:'准备',confirm_failed:'确认失败',cancel:'取消准备',fallback:'备选接入',connected:'初次接入',reconnected:'重新接入',satellite_switch:'卫星切换',gateway_switch:'网关切换',capacity_rejected:'容量拒绝',active_lost:'路径失效',unavailable:'不可用',break:'先断后连',detached:'释放',dwell_blocked:'驻留限制',decision:'规划决策',proposal:'策略提案',resource_interval:'资源段',forecast_verification:'预测校验'}
const pathString = (p: Route) => `${p.sat_id} → ${p.gateway_id}`
export function ReplayEvents({base, policy, terminal, jump}: {base: string; policy: string; terminal: string; jump: (t: number) => void}) {
  const [type,setType] = useState('')
  const [pages,setPages] = useState([0])
  const [selected,setSelected] = useState<TraceEvent | null>(null)
  const [findFailed,setFindFailed] = useState(false)
  const after = pages[pages.length-1]
  const params = new URLSearchParams({policy_id:policy, after:String(after), limit:'15'})
  if (terminal) params.set('terminal_id',terminal)
  if (type) params.set('type',type)
  const url = `${base}/events?${params}`
  const events = useQuery({queryKey:['replay-events',url], queryFn:({signal})=>get<EventPage>(url,signal), staleTime:Infinity})
  useEffect(()=>{
    if (!findFailed || !events.data || type !== 'confirm_failed' || after !== 0) return
    const first = events.data.items[0]
    if (first) { setSelected(first); jump(first.time_s) }
    setFindFailed(false)
  },[findFailed, events.data, type, after, jump])
  return <section className="rs-section"><h3>事件记录</h3>
    <div className="rs-toolbar"><Select id="replay-event-type" size="sm" labelText="事件类型" value={type} onChange={e=>{setType(e.target.value);setPages([0]);setSelected(null);setFindFailed(false)}}><option value="">全部事件</option>{Object.entries(labels).map(([k,l])=><option key={k} value={k}>{l} · {k}</option>)}</Select>
      <Button size="sm" kind="tertiary" renderIcon={Search} onClick={()=>{setPages([0]);setSelected(null);setType('confirm_failed');setFindFailed(true)}}>定位确认失败</Button></div>
    {selected && <p className="rs-highlight" role="status">已定位事件 #{selected.event_id}：{labels[selected.type] ?? selected.type}（{selected.type}），模拟时刻 {measure(selected.time_s)} s{selected.ue_id && ` · ${selected.ue_id}`}{selected.reason && ` · ${selected.reason}`}</p>}
    {!events.data ? <QueryNotice error={events.error} retry={()=>void events.refetch()}/> : events.data.items.length === 0 ? <p role="status">当前筛选没有{type === 'confirm_failed' ? '确认失败' : ''}事件。</p> :
      <div className="rs-table-wrap rs-event-log"><table className="cds--data-table cds--data-table--sm" aria-label="事件记录"><thead><tr><th>事件号 / 定位</th><th>事件 / 记录详情</th></tr></thead><tbody>
        {events.data.items.map(e=><tr key={e.event_id} className={selected?.event_id === e.event_id ? 'rs-current-event' : undefined}><th scope="row">
          <button type="button" className="rs-link-button" aria-current={selected?.event_id === e.event_id || undefined} aria-label={`跳转事件 ${e.event_id} ${e.type}，${measure(e.time_s)} 秒`} onClick={()=>{setSelected(e);jump(e.time_s)}}>#{e.event_id}</button>
          <small>{measure(e.time_s)} s</small></th>
          <td>{labels[e.type] ?? e.type}<small>{e.ue_id ?? '全局'} · {e.type}</small>
            <details><summary>{e.reason ?? e.action ?? e.trigger ?? (e.target ? pathString(e.target) : '查看事件字段')}</summary><pre>{JSON.stringify(e,null,2)}</pre></details>
          </td></tr>)}
      </tbody></table></div>}
    <div className="rs-pager"><Button kind="ghost" size="sm" disabled={pages.length < 2} onClick={()=>{setFindFailed(false);setPages(p=>p.slice(0,-1))}}>上一页事件</Button><span>第 {pages.length} 页</span><Button kind="ghost" size="sm" disabled={events.data?.next_after == null} onClick={()=>{const next=events.data?.next_after;if(next!=null)setPages(p=>[...p,next])}}>下一页事件</Button></div>
  </section>
}
