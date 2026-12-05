import { useEffect, useRef } from 'react'
import { init, use, type EChartsCoreOption, type EChartsType } from 'echarts/core'
import { BarChart, LineChart, ScatterChart } from 'echarts/charts'
import { DataZoomComponent, GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'
import { measure, type Value } from './resultData'

use([BarChart, LineChart, ScatterChart, GridComponent, TooltipComponent, LegendComponent, DataZoomComponent, SVGRenderer])

export function ResultChart({title, option}: {title: string; option: EChartsCoreOption}) {
  const node = useRef<HTMLDivElement>(null)
  const instance = useRef<EChartsType | null>(null)
  useEffect(() => {
    const el = node.current!
    const chart = init(el, 'dark', {renderer: 'svg'})
    instance.current = chart
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(el)
    return () => { observer.disconnect(); chart.dispose(); instance.current = null }
  }, [])
  useEffect(() => { instance.current?.setOption(option, {notMerge: true}) }, [option])
  return <div className="rs-chart cds--g100" role="img" aria-label={title} ref={node} />
}

// The plot is a contained g100 surface. Let ECharts' dark theme supply its
// label, axis, grid, tooltip and dataZoom colors, independent of the light page.
export const chartBase = {
  animation: false,
  backgroundColor: 'transparent',
  textStyle: {fontFamily: getComputedStyle(document.documentElement).fontFamily},
  tooltip: {trigger: 'axis', renderMode: 'richText', confine: true},
  legend: {top: 12, left: 12, right: 12, type: 'scroll'},
  grid: {top: 74, left: 16, right: 20, bottom: 16, containLabel: true},
}
export type ChartSeries = {id: string; name: string; color: string; data: Value[]}
export function ComparisonChart({title, axis, labels, series}: {title: string; axis: string; labels: string[]; series: ChartSeries[]}) {
  if (!labels.length || !series.some(s => s.data.some(v => v !== null))) return <p className="rs-note">当前范围没有已定义的{title}。</p>
  const scroll = labels.length > 12
  const option: EChartsCoreOption = {
    ...chartBase,
    grid: {...chartBase.grid, bottom: scroll ? 54 : 16},
    xAxis: {type: 'category', data: labels, axisLabel: {hideOverlap: true, rotate: labels.some(l => l.length > 6) ? 20 : 0}},
    yAxis: {type: 'value', name: axis, nameLocation: 'end'},
    dataZoom: scroll ? [{type: 'slider', xAxisIndex: 0, startValue: 0, endValue: 11, height: 18, bottom: 8, filterMode: 'filter'}] : [],
    series: series.map(s => ({type: 'bar', id: s.id, name: s.name, data: s.data, itemStyle: {color: s.color}, barMaxWidth: 44})),
  }
  return <><ResultChart title={`${title}，单位：${axis}`} option={option}/>
    <details className="rs-details"><summary>查看图表数值 · {title}</summary><div className="rs-table-wrap"><table className="cds--data-table cds--data-table--sm" ><caption>{title}（{axis}）</caption><thead><tr><th scope="col">对象</th>{series.map(s => <th key={s.id} scope="col">{s.name}</th>)}</tr></thead><tbody>{labels.map((l, i) => <tr key={l}><th scope="row">{l}</th>{series.map(s => <td key={s.id}>{measure(s.data[i])}</td>)}</tr>)}</tbody></table></div></details>
  </>
}
