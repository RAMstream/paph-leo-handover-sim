import { lazy, Suspense, useEffect, useState } from 'react';
import { Header, HeaderGlobalBar, HeaderMenuButton, HeaderMenuItem, HeaderName, HeaderNavigation, SideNav, SideNavItems, SideNavLink, SkipToContent } from '@carbon/react';
import { Add, ChartBar, CheckmarkFilled, Dashboard, InProgress, WarningFilled } from '@carbon/icons-react';
import { useQuery } from '@tanstack/react-query';
import { Link, Route, Routes, useLocation } from 'react-router-dom';
import { get, type Catalog } from './client';
import { ErrorBox, Loading, useHealth } from './common';
import { Overview } from './Overview';
import { CreateExperiment } from './CreateExperiment';
import { RunPage } from './RunPage';

const BenchmarkPage = lazy(() => import('./Results').then(module => ({ default: module.BenchmarkPage })));
const destinations = [
  {to: '/', label: '研究概览', icon: Dashboard},
  {to: '/experiments/new', label: '新建实验', icon: Add},
  {to: '/#benchmarks', label: '基准实验', icon: ChartBar},
] as const;

const connections = {
  ready: {label: '本地 API 在线', Icon: CheckmarkFilled},
  blocked: {label: '恢复受阻', Icon: WarningFilled},
  offline: {label: 'API 未连接', Icon: WarningFilled},
  connecting: {label: '连接 API…', Icon: InProgress},
};
function WorkbenchHeader({connection}: {connection: keyof typeof connections}) {
  const {pathname, hash} = useLocation();
  const [expanded, setExpanded] = useState(false);
  const {label, Icon} = connections[connection];
  const section = pathname.startsWith('/benchmarks/') || (pathname === '/' && hash === '#benchmarks')
    ? '/#benchmarks' : pathname.startsWith('/runs/') ? '/' : pathname;
  const current = section === pathname ? 'page' : 'location';
  function dismiss() {
    setExpanded(false);
    document.getElementById('navigation-toggle')?.focus();
  }
  useEffect(() => {
    if (!expanded) return;
    const desktop = window.matchMedia('(min-width: 66rem)');
    const resized = () => { if (desktop.matches) setExpanded(false); };
    desktop.addEventListener('change', resized);
    return () => desktop.removeEventListener('change', resized);
  }, [expanded]);
  return <div className="cds--g100" onKeyDown={event => { if (expanded && event.key === 'Escape') dismiss(); }}>
    <Header aria-label="PAPH 星地切换工作台">
      <SkipToContent href="#content">跳至主要内容</SkipToContent>
      <HeaderMenuButton id="navigation-toggle" aria-label={expanded ? '关闭主导航' : '打开主导航'} aria-controls={expanded ? 'mobile-navigation' : undefined}
        aria-expanded={expanded} isActive={expanded} onClick={() => setExpanded(!expanded)}/>
      <HeaderName as={Link} to="/" prefix="PAPH" onClick={() => setExpanded(false)}>星地切换工作台</HeaderName>
      <HeaderNavigation aria-label="主导航">{destinations.map(({to, label}) =>
        <HeaderMenuItem key={to} as={Link} to={to} aria-current={section === to ? current : undefined} isActive={section === to}>{label}</HeaderMenuItem>)}</HeaderNavigation>
      <HeaderGlobalBar><span className="connection-state"><Icon size={16} aria-hidden="true" className={connection}/>{label}</span></HeaderGlobalBar>
      {expanded && <SideNav id="mobile-navigation" aria-label="主导航" expanded isPersistent={false}
        onOverlayClick={dismiss} onBlur={event => {
          if (!event.currentTarget.contains(event.relatedTarget) && event.relatedTarget?.id !== 'navigation-toggle') setExpanded(false);
        }}>
        <SideNavItems>{destinations.map(({to, label, icon}) =>
          <SideNavLink key={to} as={Link} to={to} renderIcon={icon} isActive={section === to} aria-current={section === to ? current : undefined}
            onClick={() => setExpanded(false)}>{label}</SideNavLink>)}</SideNavItems>
      </SideNav>}
    </Header>
  </div>;
}

export function App() {
  const health = useHealth();
  const catalog = useQuery({ queryKey: ['catalog'], queryFn: ({ signal }) => get<Catalog>('/catalog', signal) });
  const location = useLocation();
  const blocked = health.data?.runner === 'recovery_blocked';
  const catalogReady = !!catalog.data;
  useEffect(() => {
    const title = location.pathname === '/' ? '研究概览' : location.pathname === '/experiments/new' ? '新建实验' : location.pathname.startsWith('/runs/') ? '运行详情' : location.pathname.startsWith('/benchmarks/') ? '基准实验' : '页面未找到';
    document.title = `${title} · PAPH 星地切换工作台`;
    if (location.hash === '#benchmarks' && catalogReady) {
      document.getElementById('benchmarks')?.focus();
    } else {
      document.getElementById('content')?.focus({ preventScroll: true });
      document.documentElement.scrollTop = 0;
    }
  }, [location.pathname, location.hash, catalogReady]);
  return <><WorkbenchHeader connection={health.error ? 'offline' : blocked ? 'blocked' : health.data ? 'ready' : 'connecting'}/>
    <main id="content" tabIndex={-1} className="workspace">
    {health.error && <ErrorBox error={health.error} retry={() => void health.refetch()}/>}
    {blocked && <div className="warning-box" role="alert">队列恢复受阻，暂停新任务。已发布结果可读取。<button type="button" className="text-action" onClick={() => void health.refetch()}>重新检查</button></div>}
    {catalog.error && <ErrorBox error={catalog.error} retry={() => void catalog.refetch()}/>}
    {catalog.isPending && <Loading>正在载入实验目录…</Loading>}
    {catalog.data && <Routes><Route path="/" element={<Overview catalog={catalog.data}/>}/><Route path="/experiments/new" element={<CreateExperiment catalog={catalog.data} blocked={blocked}/>}/><Route path="/runs/:id" element={<RunPage catalog={catalog.data}/>}/><Route path="/benchmarks/:id" element={<Suspense fallback={<Loading>正在载入基准实验…</Loading>}><BenchmarkPage catalog={catalog.data}/></Suspense>}/><Route path="*" element={<section className="empty-block"><h1>未找到页面</h1><Link to="/">返回研究概览</Link></section>}/></Routes>}
    </main><footer className="site-footer"><span>PAPH · 多终端星地网络仿真</span><a href="/licenses/NOTICE.txt">开源组件与署名</a></footer></>;
}
