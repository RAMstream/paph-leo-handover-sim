import { useId, useState, type ReactNode } from 'react';
import { Callout, InlineLoading, Tag } from '@carbon/react';
import { ArrowLeft, Information } from '@carbon/icons-react';
import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { get, type Catalog, type RunItem, type RunStatus } from './client';
import './workflow.css';

export function ContextInfo({ label, heading, children }: { label: string; heading: ReactNode; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return <div className="context-info">
    <div className="context-info-heading">{heading}
      <button type="button" aria-label={label} aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
        <Information size={18} aria-hidden="true"/>
      </button>
    </div>
    <div id={id} className="context-info-body" hidden={!open}>{children}</div>
  </div>;
}

export const statusLabel: Record<RunStatus, string> = {
  queued: '排队中', running: '运行中', succeeded: '已完成', incomplete: '不完整', failed: '失败', cancelled: '已取消',
};
const statusType = {
  queued: 'cool-gray', running: 'blue', succeeded: 'green', incomplete: 'purple', failed: 'red', cancelled: 'gray',
} as const satisfies Record<RunStatus, string>;
export function Status({ value }: { value: string }) {
  return <Tag as="span" size="sm" type={statusType[value as RunStatus] ?? 'gray'}>{statusLabel[value as RunStatus] ?? value}</Tag>;
}
export function isActive(status?: RunStatus) { return status === 'queued' || status === 'running'; }
export function useRun(id: string, initial?: RunItem) {
  return useQuery({
    queryKey: ['run', id], queryFn: ({ signal }) => get<RunItem>(`/runs/${encodeURIComponent(id)}`, signal),
    initialData: initial,
    staleTime: 0,
    refetchOnMount: initial ? false : true,
    refetchInterval: query => isActive(query.state.data?.status) ? 500 : false,
  });
}
export function useHealth() {
  return useQuery({ queryKey: ['health'], queryFn: ({ signal }) => get<{ status: 'ok' | 'recovery_blocked'; runner: 'ready' | 'recovery_blocked' }>('/health', signal) });
}
export function ErrorBox({ error, retry }: { error: unknown; retry?: () => void }) {
  const titleId = useId();
  const message = error instanceof TypeError ? '无法连接 API，请检查服务地址或网络连接。' : error instanceof Error ? error.message : '请求未成功。';
  return <Callout role="alert" kind="error" lowContrast statusIconDescription="错误" title="请求失败" titleId={titleId}
    subtitle={message} actionButtonLabel={retry ? '重试' : undefined} onActionButtonClick={retry}/>;
}
export function Loading({ children }: { children: string }) {
  return <InlineLoading role="status" aria-live="polite" iconDescription="载入中" description={children}/>;
}
export function WorkflowHeader({ context, title, status, action, children }: {
  context: string; title: string; status?: ReactNode; action?: ReactNode; children?: ReactNode;
}) {
  return <header className="wf-header">
    <div className="wf-parent"><Link to="/"><ArrowLeft size={16} aria-hidden="true"/>研究概览</Link><span aria-hidden="true">/</span>{context}</div>
    <div className="wf-title-row">
      <div className="wf-title"><h1>{title}</h1>{status}</div>
      {action}
    </div>
    {children}
  </header>;
}
export function scenarioLabel(catalog: Catalog, id: string) { return catalog.scenarios.find(s => s.id === id)?.label ?? id; }
export function policyLabel(catalog: Catalog, id: string) { return catalog.policies.find(p => p.id === id)?.label ?? id; }
export function datasetLabel(catalog: Catalog, id: string) { return catalog.datasets.find(d => d.id === id)?.label ?? id; }
export function dateLabel(value: string | null) {
  if (!value) return '未记录';
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? value : time.toLocaleString('zh-CN', { hour12: false });
}
