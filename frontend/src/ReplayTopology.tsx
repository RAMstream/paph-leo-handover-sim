import { useId } from 'react'
import { type Frame } from './resultData'

type Edge = {from:string;to:string;column:0|1;pending:boolean;ues:string[]}
export function ReplayTopology({terminals}: {terminals:Frame['terminals']}) {
  const title = useId()
  const nodes = [new Set<string>(),new Set<string>(),new Set<string>()]
  const edges = new Map<string, Edge>()
  function add(column:0|1,from:string,to:string,pending:boolean,ue:string) {
    const key = JSON.stringify([column,from,to,pending])
    const edge=edges.get(key)
    if(edge) edge.ues.push(ue); else edges.set(key,{column,from,to,pending,ues:[ue]})
  }
  for (const ue of terminals) {
    nodes[0].add(ue.site_id)
    for (const phase of ['active','pending'] as const) {
      const path=ue[phase]
      if(!path) continue
      nodes[1].add(path.sat_id); nodes[2].add(path.gateway_id)
      add(0,ue.site_id,path.sat_id,phase==='pending',ue.id)
      add(1,path.sat_id,path.gateway_id,phase==='pending',ue.id)
    }
  }
  const cols=nodes.map(set=>[...set].sort())
  const height=Math.max(130,58+Math.max(...cols.map(c=>c.length))*34)
  const pos=cols.map(col=>new Map(col.map((id,i)=>[id,36+(i+.5)*(height-44)/col.length])))
  const xs=[130,390,650], half=108
  const x = (value:number) => `${100 * value / 780}%`
  return <div className="rs-topology cds--g100">
    <div className="rs-graph-legend"><span>当前关联</span><span>待确认目标</span></div>
    <div className="rs-graph-scroll"><svg width="100%" height={height} role="img" aria-labelledby={title}><title id={title}>已记录关联：{nodes[0].size} 个站点、{nodes[1].size} 颗关联或待确认卫星、{nodes[2].size} 个关联或待确认网关</title>
    {['站点','卫星','网关'].map((l,i)=><text key={l} x={x(xs[i])} y={20} textAnchor="middle" className="rs-graph-heading">{l}</text>)}
    <svg width="100%" height={height} viewBox={`0 0 780 ${height}`} preserveAspectRatio="none" aria-hidden="true">
    {[...edges.values()].map(e=>{const x1=xs[e.column]+half, x2=xs[e.column+1]-half, offset=e.pending?3:-3
      const y1=pos[e.column].get(e.from)!+offset, y2=pos[e.column+1].get(e.to)!+offset, mid=(x1+x2)/2
      return <path key={JSON.stringify([e.column,e.from,e.to,e.pending])} d={`M${x1} ${y1} C${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`} fill="none" stroke={e.pending?'var(--cds-support-warning)':'var(--cds-link-primary)'} vectorEffect="non-scaling-stroke" strokeWidth={1.5+Math.min(3,Math.log2(e.ues.length))} strokeDasharray={e.pending?'5 3':undefined}><title>{e.from} → {e.to}：{e.pending?'准备中':'当前关联'}，{e.ues.length} UE（{e.ues.join('、')}）</title></path>
    })}
    </svg>
    {cols.map((col,i)=>col.map(id=>{const y=pos[i].get(id)!;return <g key={`${i}:${id}`}><rect x={x(xs[i]-half)} y={y-13} width={x(2*half)} height={26} fill="var(--cds-layer-01)" stroke="var(--cds-border-strong-01)"/><text textAnchor="middle" x={x(xs[i])} y={y+4}>{id}</text></g>}))}
  </svg></div>{!edges.size && <p className="rs-note">此帧未记录当前或待确认路径。</p>}</div>
}
