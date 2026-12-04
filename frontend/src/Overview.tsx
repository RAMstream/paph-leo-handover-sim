import { type ReactNode } from 'react';
import {
  Button, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, Tag, Tile,
} from '@carbon/react';
import { Add, ChevronDown, Renew } from '@carbon/icons-react';
import { useInfiniteQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { get, type BenchmarkItem, type Catalog, type Page, type RunItem } from './client';
import { ContextInfo, dateLabel, ErrorBox, isActive, Loading, scenarioLabel, Status, useRun } from './common';
import './overview.css';

function useListing<T>(kind: 'benchmarks' | 'runs') {
  return useInfiniteQuery({
    queryKey: ['listing', kind], initialPageParam: '',
    queryFn: ({ pageParam, signal }) => {
      const params = new URLSearchParams({ limit: '8' });
      if (pageParam) params.set('cursor', pageParam);
      return get<Page<T>>(`/${kind}?${params}`, signal);
    },
    getNextPageParam: last => last.next_cursor ?? undefined,
  });
}

function MissionHeader() {
  return <header className="overview-mission">
    <div className="overview-title">
      <p className="overview-eyebrow" lang="en">PAPH / LOW EARTH ORBIT</p>
      <h1>研究概览</h1>
    </div>
    <section className="overview-intro" aria-label="模型边界">
      <ContextInfo label="模型边界说明" heading={<p className="overview-lead">多个终端争用同一颗卫星和网关时，切换策略如何分配容量？</p>}>
        轨道来自合成星座或冻结 TLE；业务、天气和容量由模型设定。
      </ContextInfo>
    </section>
    <div className="overview-start">
      <Button as={Link} to="/experiments/new" renderIcon={Add}>新建实验</Button>
    </div>
    <div className="overview-figure" aria-hidden="true">
      <span className="overview-satellite" />
      <span className="overview-figure-label" lang="en">SATELLITE</span>
    </div>
  </header>;
}

function ModelValue({ label, value, unit, detail }: {
  label: string; value: number; unit: string; detail?: string;
}) {
  const amount = <span className="overview-measure">{value} <small>{unit}</small></span>;
  return <Tile>
    <dt>{label}</dt>
    <dd>{detail ? <ContextInfo label={`${label}说明`} heading={amount}>{detail}</ContextInfo> : amount}</dd>
  </Tile>;
}

function ModelValues({ assumptions }: { assumptions: Catalog['assumptions'] }) {
  return <dl className="overview-model" aria-label="模型参数">
    <ModelValue label="基准卫星带宽" value={assumptions.bandwidth_hz / 1e6} unit="MHz" detail="带宽用于卫星接入。网关馈电单独计量，同一网关的终端共享容量。" />
    <ModelValue label="仿真微步" value={assumptions.dt_sim} unit="s" />
    <ModelValue label="规划周期" value={assumptions.dt_plan} unit="s" />
    <ModelValue label="切换确认延迟" value={assumptions.confirm_delay_s} unit="s" />
  </dl>;
}

const indexes = {
  runs: {
    title: '近期任务',
    columns: ['场景 / 运行 ID', '状态', '规模 / 模拟时长', '策略数', '创建时间（本地）'],
    loading: '正在读取任务列表…', more: '更多任务',
  },
  benchmarks: {
    title: '基准实验',
    columns: ['基准实验 ID', '实验集', '状态', '已收录 / 计划案例'],
    loading: '正在读取基准实验索引…', more: '更多基准实验',
  },
} as const;

function IndexSection<T>({ kind, renderRow, empty }: {
  kind: keyof typeof indexes; renderRow: (item: T) => ReactNode; empty: ReactNode;
}) {
  const query = useListing<T>(kind);
  const pages = query.data?.pages;
  const { title, columns, loading, more } = indexes[kind];
  const titleId = `${kind}-title`;
  return <section className="overview-index" id={kind} aria-labelledby={titleId} tabIndex={-1}>
    <header className="overview-index-heading">
      <h2 id={titleId}>{title}</h2>
      <Button kind="ghost" size="sm" renderIcon={Renew} onClick={() => void query.refetch()}
        disabled={query.isFetching} aria-label={`刷新${title}`}>刷新</Button>
    </header>
    {query.isPending && <Loading>{loading}</Loading>}
    {query.error && <ErrorBox error={query.error} retry={() => void query.refetch()} />}
    {pages && (pages.some(page => page.items.length) ?
      <Table size={kind === 'runs' ? 'xl' : 'lg'} className={`overview-table overview-table-${kind}`} aria-labelledby={titleId}>
        <TableHead><TableRow>{columns.map(column => <TableHeader key={column}>{column}</TableHeader>)}</TableRow></TableHead>
        <TableBody>{pages.map(page => page.items.map(renderRow))}</TableBody>
      </Table> : <div className="empty-block">{empty}</div>)}
    {query.hasNextPage && <div className="overview-more">
      <Button kind="ghost" size="sm" renderIcon={ChevronDown} disabled={query.isFetching}
        onClick={() => void query.fetchNextPage()}>{more}</Button>
    </div>}
  </section>;
}

function RunRow({ run, catalog }: { run: RunItem; catalog: Catalog }) {
  return <TableRow>
    <TableCell>
      <Link to={`/runs/${encodeURIComponent(run.run_id)}`} title={run.run_id}>{scenarioLabel(catalog, run.scenario_id)}</Link>
      <code className="overview-run-id">{run.run_id}</code>
    </TableCell>
    <TableCell><Status value={run.status} /></TableCell>
    <TableCell data-label="终端 / 时长">{run.terminal_count} UE · {run.duration_s} s</TableCell>
    <TableCell data-label="策略数">{run.policy_ids.length}</TableCell>
    <TableCell data-label="创建（本地）"><time dateTime={run.created_at ?? undefined}>{dateLabel(run.created_at)}</time></TableCell>
  </TableRow>;
}

function ActiveRow({ run, catalog }: { run: RunItem; catalog: Catalog }) {
  const live = useRun(run.run_id, run);
  return <>
    <RunRow run={live.data ?? run} catalog={catalog} />
    {live.error && <TableRow><TableCell colSpan={indexes.runs.columns.length}>
      <ErrorBox error={live.error} retry={() => void live.refetch()} />
    </TableCell></TableRow>}
  </>;
}

function BenchmarkRow({ item }: { item: BenchmarkItem }) {
  return <TableRow>
    <TableCell><Link className="overview-benchmark-id" to={`/benchmarks/${encodeURIComponent(item.benchmark_id)}`}>{item.benchmark_id}</Link></TableCell>
    <TableCell data-label="实验集"><div className="overview-profile">{item.profile}
      {item.profile === 'smoke' && <Tag type="gray" size="sm">仅功能验证</Tag>}
    </div></TableCell>
    <TableCell><Status value={item.status} /></TableCell>
    <TableCell data-label="案例 / 计划">{item.case_count} / {item.expected_case_count}</TableCell>
  </TableRow>;
}

export function Overview({ catalog }: { catalog: Catalog }) {
  return <div className="overview">
    <MissionHeader />
    <ModelValues assumptions={catalog.assumptions} />
    <IndexSection<RunItem> kind="runs" renderRow={run => isActive(run.status)
      ? <ActiveRow key={run.run_id} run={run} catalog={catalog} />
      : <RunRow key={run.run_id} run={run} catalog={catalog} />}
      empty={<><strong>暂无运行记录</strong> · <Link to="/experiments/new">配置第一个实验</Link></>} />
    <IndexSection<BenchmarkItem> kind="benchmarks" renderRow={item => <BenchmarkRow key={item.benchmark_id} item={item} />}
      empty={<strong>暂无已发布的基准实验</strong>} />
  </div>;
}
