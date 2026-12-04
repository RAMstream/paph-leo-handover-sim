import { Button } from '@carbon/react'
import { Download } from '@carbon/icons-react'
import { download } from './client'
import { ContextInfo } from './common'

const artifactLabels: Record<string,string> = {bundle: '下载完整 ZIP', manifest: '运行清单（JSON）', config: '已解析配置（JSON）', exogenous: '共享外生输入（NPZ）', statistics: '配对统计（CSV）', policy_metrics: '策略指标（CSV）', paired_figure: '配对差异图', summary: '指标汇总（JSON）', trace: '完整轨迹（NPZ）', events: '完整事件（JSONL）', timing: '计算计时（CSV）', scaling_samples: '计算样本（CSV）', scaling: '扩展性汇总（JSON）'}
export function Exports({kind, id, keys}: {kind: 'runs' | 'benchmarks'; id: string; keys: string[]}) {
  const artifacts = [...new Set(['manifest', ...keys])].filter(key => key !== 'bundle')
  const link = (key: string) => {
    const colon = key.indexOf(':'); const base = colon === -1 ? key : key.slice(0, colon)
    return <li key={key}><a href={download(kind, id, key)} download><span>{artifactLabels[base] ?? base}{colon !== -1 && ` · ${key.slice(colon + 1)}`}</span><Download size={16} aria-hidden="true"/></a></li>
  }
  return <section className="rs-section rs-export-section" id="published-exports"><div className="rs-section-bar">
    <ContextInfo label="导出文件校验说明" heading={<h2>数据导出</h2>}>
      解压完整 ZIP 后，运行 <code>paph replay &lt;目录&gt; --verify</code> 校验清单中的文件。
    </ContextInfo>
    <Button as="a" href={download(kind, id, 'bundle')} download size="md" renderIcon={Download}>{artifactLabels.bundle}</Button></div>
    <ul className="rs-exports">{artifacts.filter(k => !k.includes(':')).map(link)}</ul>
    {artifacts.some(k => k.includes(':')) && <details className="rs-details"><summary>分策略下载完整轨迹、事件与计时</summary><ul className="rs-exports">{artifacts.filter(k => k.includes(':')).map(link)}</ul></details>}</section>
}

export function QueryNotice({error, retry}: {error?: Error | null; retry?: () => void}) {
  return error ? <div role="alert" className="rs-warning">读取失败：{error.message} {retry && <Button kind="ghost" size="sm" onClick={retry}>重试</Button>}</div> : <p role="status" className="rs-note">正在读取已保存的数据…</p>
}
