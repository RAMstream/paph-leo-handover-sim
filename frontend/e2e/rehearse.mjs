// Standalone: never collected by Playwright Test; operates on an already-running local workbench.
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { access, link, lstat, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs, promisify } from 'node:util';
import { chromium, expect } from '@playwright/test';
import { interval, measure, metricLabels, policyLabel, statusText } from '../src/resultData.ts';

const { values: {url, store, output} } = parseArgs({options: Object.fromEntries(['url', 'store', 'output'].map(k => [k, {type:'string'}]))});
assert(url && store && output && isAbsolute(store) && isAbsolute(output), 'Usage: node rehearse.mjs --url http://127.0.0.1:5173 --store ABS_ARTIFACTS --output ABS_REHEARSAL_JSON');
const base = new URL(url);
const local = u => ['127.0.0.1','[::1]','localhost'].includes(u.hostname) && ['http:', 'https:'].includes(u.protocol) && !u.username && !u.password;
assert(local(base) && base.href === base.origin+'/', 'Use a local workbench origin, without credentials, query or path');
const project = fileURLToPath(new URL('../../', import.meta.url));
const policies = ['strongest_signal','coordinated_nominal','risk_aware_mpc'];
const inputs = {scenario_id:'gateway', seed:42, terminal_count:8, duration_s:60, horizon_steps:6, candidate_limit:4, orbit_dataset_id:'synthetic'};
const limit_s = 420, start = performance.now(), started_utc = new Date().toISOString();
const wall = () => (performance.now()-start)/1000;
const remaining = () => { const ms = Math.floor((limit_s-wall())*1000); assert(ms > 0, '420 s rehearsal deadline exceeded'); return ms; };
const abort = AbortSignal.timeout(remaining());
const execute = promisify(execFile);
async function uv(...args) {
  const {stdout} = await execute('uv',['run','--frozen','--offline',...args], {cwd:project, signal:abort, timeout:remaining(), maxBuffer:2**22,
    env:{...process.env, OPENBLAS_NUM_THREADS:'1', MKL_NUM_THREADS:'1', OMP_NUM_THREADS:'1'}});
  return stdout;
}
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const json = async path => JSON.parse(await readFile(path,'utf8'));
const fileHash = async path => { const h=createHash('sha256'); for await (const chunk of createReadStream(path)) h.update(chunk); return h.digest('hex'); };
const id = value => { assert.match(value,/^[A-Za-z0-9][A-Za-z0-9_.-]*$/); return value; };
const sameIds = (actual, expected) => assert.deepEqual([...actual].sort(),[...expected].sort());
async function api(path, params) {
  const u = new URL('/api/v1/'+path,base); if (params) u.search = new URLSearchParams(params);
  const resp = await fetch(u,{signal:abort,redirect:'error'});
  assert.equal(resp.status,200, `Preflight or evidence read failed: GET ${u.pathname} → ${resp.status}`);
  return resp.json();
}
async function stage(name, work) {
  const before=performance.now(); const details=await work(); remaining();
  steps.push({name,elapsed_s:(performance.now()-before)/1000,...details});
}
const steps=[];

// Pin the served summaries to the submitted local store, and require every registered
// arm and timing row. An indeterminate or failed scientific gate is NOT a failed run.
async function study(profile, manifest, design) {
  const root=join(store,'benchmarks',profile), bid=id(manifest.benchmark_id);
  assert.deepEqual([manifest.schema_version,manifest.kind,manifest.profile,manifest.dataset_id,manifest.profile_config.purpose,manifest.status],
                   [2,'benchmark',profile,'synthetic','research','succeeded']);
  assert.deepEqual(manifest.case_design,design); sameIds(manifest.expected_case_ids,Object.keys(design));
  const {benchmark, ...summary}=await api(`benchmarks/${bid}/summary`);
  assert.deepEqual([benchmark.benchmark_id,benchmark.profile,benchmark.status,summary.benchmark_id,summary.profile,summary.status],
                   [bid,profile,'succeeded',bid,profile,'succeeded']);
  assert(benchmark.cases.every(c=>c.status==='succeeded')); sameIds(benchmark.cases.map(c=>c.case_id),manifest.expected_case_ids);
  const entry=manifest.summary_artifacts.summary;
  assert(entry.path.split('/').every(p=>/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(p)));
  const localPath=join(await realpath(root),entry.path); assert.equal(await realpath(localPath),localPath);
  const bytes=await readFile(localPath); assert.equal(hash(bytes),entry.sha256);
  assert.deepEqual(summary, JSON.parse(bytes));
  assert.deepEqual(await api(`benchmarks/${bid}/artifacts/manifest`),manifest);
  assert(summary.rows.every(r=>r.status==='succeeded' && r.timing_status==='succeeded'));
  sameIds(summary.rows.map(r=>`${r.case_id}:${r.policy_id}`),Object.entries(design).flatMap(([c,s])=>s.policy_ids.map(p=>`${c}:${p}`)));
  for (const k of ['cases','policies','timings','timings_not_run']) assert.equal(summary.failures[k],0);
  assert.equal(summary.bootstrap.confidence,.95);
  return {bid,manifest,summary};
}
function comparison(study, variant, baselineVariant, baselineId, n) {
  const rows=study.summary.statistics.filter(s=>s.scope==='overall' && s.metric==='p10_satisfaction' && s.policy_id==='risk_aware_mpc' && s.variant===variant && s.baseline_variant===baselineVariant && s.baseline_id===baselineId);
  assert.equal(rows.length,1); const s=rows[0];
  assert.deepEqual([s.n,s.expected_n,s.failed_pairs,s.failed_case_pairs,s.undefined_pairs],[n,n,0,0,0]);
  assert(Number.isFinite(s.absolute_diff) && s.absolute_ci?.length===2 && s.absolute_ci.every(Number.isFinite));
  return s;
}
async function preflight() {
  const profiles=['paper','ablation'];
  const docs=await Promise.all(profiles.map(p=>json(join(store,'benchmarks',p,'manifest.json'))));
  const ui=await json(join(store,'ui','manifest.json'));
  const fixtureId=id(ui.run_id); assert.equal(ui.schema_version,1); assert.equal(ui.images.replay_1440.run_id,fixtureId);
  // Read the installed preregistration, not a second hand-maintained matrix or a small substitute.
  const designs=JSON.parse(await uv('python','-c',"import json; from paph.benchmark.runner import case_specs; print(json.dumps({p:{s.case_id:s.design() for s in case_specs(p)} for p in ('paper','ablation')}))"));
  const [paper,ablation]=await Promise.all(profiles.map((p,i)=>study(p,docs[i],designs[p])));
  for (const k of ['selection_hash','calibration_hash','code_hash','dependency_hash']) {
    assert.match(paper.manifest[k],/^[a-f0-9]{64}$/); assert.equal(paper.manifest[k],ablation.manifest[k]);
  }
  assert.equal(paper.summary.gates.registered_design_matches,true);
  assert(['passed','failed','indeterminate'].includes(paper.summary.gates.status));
  assert.equal(paper.summary.strongest_baseline,paper.manifest.strongest_baseline);
  const primary=comparison(paper,'main','main',paper.summary.strongest_baseline,10);
  const removal=comparison(ablation,'fairness_disabled','reference','risk_aware_mpc',5);
  const [catalog,health,fixture,events]=await Promise.all([api('catalog'),api('health'),api(`runs/${fixtureId}/summary`),
    api(`runs/${fixtureId}/events`,{policy_id:'strongest_signal',terminal_id:'UE-001',type:'confirm_failed',limit:1})]);
  assert.equal(health.status,'ok'); assert.equal(fixture.run.run_id,fixtureId); assert.equal(fixture.run.status,'succeeded');
  assert.equal(fixture.run.scenario_id,'tiny'); assert.equal(fixture.run.orbit_dataset_id,'fixture'); assert.equal(fixture.policies.strongest_signal.status,'succeeded');
  const failure=events.items[0]; assert.deepEqual([failure?.type,failure?.ue_id,failure?.time_s],['confirm_failed','UE-001',.5]);
  const calibration=catalog.datasets.find(d=>d.id==='synthetic')?.calibration;
  assert.equal(calibration?.purpose,'demo','Register the synthetic demo calibration with the local API');
  assert.match(calibration.sha256,/^[a-f0-9]{64}$/);
  return {paper,ablation,primary,removal,fixtureId,failure,catalog,calibration};
}
async function setup(page, proof) {
  await page.goto('/');
  await page.getByRole('button',{name:'模型边界说明'}).click();
  await expect(page.getByText(/轨道来自合成星座或冻结 TLE/)).toBeVisible();
  await page.getByRole('navigation',{name:'主导航'}).getByRole('link',{name:'新建实验'}).click();
  await page.getByLabel('实验场景').selectOption(inputs.scenario_id);
  await page.getByLabel('轨道数据集').selectOption(inputs.orbit_dataset_id);
  await expect(page.getByText('中间 20% 的模拟时段北网关容量降至 5 Mbit/s')).toBeVisible();
  for (const [label,key] of [['随机种子','seed'],['终端数','terminal_count'],['模拟时长','duration_s'],['规划窗口 H','horizon_steps'],['候选上限 K','candidate_limit']]) {
    await page.getByLabel(label,{exact:true}).fill(String(inputs[key]));
  }
  for (const p of proof.catalog.policies) await page.getByRole('checkbox',{name:new RegExp(p.id)}).setChecked(policies.includes(p.id));
  await expect(page.getByRole('checkbox',{checked:true})).toHaveCount(3);
  await page.getByText('校准库指纹',{exact:true}).click();
  await expect(page.getByText(`SHA-256 · ${proof.calibration.sha256}`)).toBeVisible();
  return {inputs,calibration:proof.calibration,model_assumptions:proof.catalog.assumptions};
}
async function launchRun(page,proof) {
  const [response]=await Promise.all([page.waitForResponse(r=>r.request().method()==='POST' && new URL(r.url()).pathname==='/api/v1/runs'),page.getByRole('button',{name:'提交实验'}).click()]);
  assert.equal(response.status(),202); const {policy_ids,...request}=response.request().postDataJSON();
  sameIds(policy_ids,policies); assert.deepEqual(request,inputs);
  const runId=id((await response.json()).run_id);
  console.error(`Submitted live rehearsal run: ${runId}`);
  await expect(page).toHaveURL(new URL(`/runs/${runId}`,base).href);
  await expect(page.getByRole('button',{name:'取消任务'})).toBeEnabled();
  // Wait for a real worker report (not the queued spinner or 0 / 0 initial state).
  const progress=await page.waitForFunction(()=>{
    const t=document.querySelector('#tick-progress'),p=document.querySelector('#policy-progress');
    return t?.max>0 && p?.max===3 && (t.value>0 || p.value>0) && {tick:t.value,total_ticks:t.max,completed_policies:p.value,total_policies:p.max};
  },null,{timeout:remaining()});
  const observed=await progress.jsonValue();
  const completed=page.getByRole('heading',{name:'服务指标'});
  await completed.or(page.getByRole('heading',{name:/任务失败|任务已取消/})).first().waitFor({timeout:remaining()});
  await expect(completed).toBeVisible();
  const summary=await api(`runs/${runId}/summary`);
  assert.equal(summary.run.status,'succeeded'); assert.equal(summary.run.run_id,runId);
  sameIds(summary.run.policy_ids,policies); assert.equal(summary.terminals.length,8);
  assert.equal(summary.calibration_hash,proof.calibration.sha256);
  const table=page.getByRole('table').filter({has:page.getByRole('columnheader',{name:'关键损失',exact:true})});
  for (const p of policies) { assert.equal(summary.policies[p].status,'succeeded'); await expect(table.getByRole('rowheader',{name:policyLabel(proof.catalog,p),exact:true})).toBeVisible(); }
  await page.getByText('复现指纹',{exact:true}).click();
  await expect(page.getByText(summary.code_hash,{exact:true})).toBeVisible();
  return {runId,summary,details:{run_id:runId,progress:observed,cancel_available:true,code_sha256:summary.code_hash,run_wall_s:summary.run.wall_time_s}};
}
async function ledger(page,title,resource,unit) {
  const row=page.getByRole('table',{name:title}).getByRole('row').filter({has:page.getByRole('rowheader',{name:resource.id,exact:true})});
  const values=['used','reserved','budget'].map(key=>resource[`${key}_${unit}`]);
  await row.scrollIntoViewIfNeeded();
  assert(values.every(Number.isFinite)); await expect(row.getByRole('cell')).toHaveText(values.map(x=>measure(x)));
}
async function replay(page,run,proof) {
  await page.getByRole('tab',{name:'切换回放'}).click();
  const strategy=page.getByLabel('回放策略'), ue=page.getByLabel('回放终端（UE）');
  const frames=[], p='risk_aware_mpc'; await strategy.selectOption(p);
  // The next 30 s viewport starts inside the actual [24,36) gateway event.
  await page.getByRole('button',{name:'下一时间窗'}).click();
  await expect(page.getByRole('slider',{name:'模拟时间（s）'})).toHaveValue('30');
  for (const {id:terminal_id} of run.summary.terminals.slice(0,2)) {
    await ue.selectOption(terminal_id);
    const {frame}=await api(`runs/${run.runId}/trace`,{policy_id:p,terminal_id,from_s:30,to_s:30.5,at_s:30,max_points:1});
    assert.equal(frame.time_s,30); assert.equal(frame.terminals.length,1);
    const t=frame.terminals[0]; assert.equal(t.id,terminal_id); assert(Number.isFinite(t.queue_bits));
    await expect(page.getByRole('heading',{name:'关联拓扑 · 已记录帧 30 s'})).toBeVisible();
    const row=page.getByRole('row').filter({has:page.getByRole('rowheader',{name:`${t.site_id} / ${t.id}`,exact:true})});
    await expect(row.getByRole('cell').last()).toHaveText(measure(t.queue_bits));
    const gateway=frame.gateways.find(g=>g.id==='GW-North');
    const satellite=frame.satellites.find(s=>s.id===(t.active??t.pending)?.sat_id) ?? frame.satellites[0];
    await ledger(page,'卫星接入 airtime（s）',satellite,'s'); await ledger(page,'网关馈电（bit）',gateway,'bits');
    await expect(page.getByLabel('时间轴指标')).toHaveValue('queue_bits');
    frames.push({time_s:frame.time_s,terminal:t,gateway,satellite});
  }
  // Prefer a failure in the live data; if there is none, clearly switch provenance.
  let failure, policy, runId=run.runId, source='本次运行的已保存轨迹';
  for (const candidate of [p,...policies.filter(id=>id!==p)]) {
    const {items}=await api(`runs/${runId}/events`,{policy_id:candidate,type:'confirm_failed',limit:1});
    if (items.length) { failure=items[0]; policy=candidate; break; }
  }
  if (!failure) {
    source='已保存回放：tiny 验证场景（非现场故障）'; runId=proof.fixtureId; failure=proof.failure; policy='strongest_signal';
    await page.goto(`/runs/${runId}`); await page.getByRole('tab',{name:'切换回放'}).click();
    await expect(page.getByText('已保存回放',{exact:true})).toBeVisible();
  }
  await strategy.selectOption(policy); await ue.selectOption(failure.ue_id);
  await page.getByRole('button',{name:'定位确认失败'}).click();
  const event=page.getByText(new RegExp(`已定位事件 #${failure.event_id}：.*confirm_failed`));
  await expect(event).toContainText(failure.ue_id);
  await event.scrollIntoViewIfNeeded();
  await expect(page.getByRole('slider',{name:'模拟时间（s）'})).toHaveValue(String(failure.time_s));
  await expect(page.getByRole('heading',{name:`关联拓扑 · 已记录帧 ${measure(failure.time_s)} s`})).toBeVisible();
  return {window_s:[24,36],policy_id:p,frames,failure:{source,run_id:runId,policy_id:policy,event_id:failure.event_id,time_s:failure.time_s,ue_id:failure.ue_id,type:failure.type,reason:failure.reason}};
}
async function openStudy(page,study) {
  await page.getByRole('navigation',{name:'主导航'}).getByRole('link',{name:'研究概览'}).click();
  const list=page.getByRole('region',{name:'基准实验'}), rows=list.getByRole('row');
  await expect(list.getByRole('table')).toBeVisible();
  const found=list.getByRole('link',{name:study.bid,exact:true});
  while (!(await found.count())) {
    const old=await rows.count(); await list.getByRole('button',{name:'更多基准实验'}).click();
    await expect.poll(()=>rows.count()).toBeGreaterThan(old);
  }
  await found.click(); await expect(page.getByRole('heading',{name:`Benchmark · ${study.manifest.profile}`})).toBeVisible();
  await expect(page.getByText(study.bid,{exact:true})).toBeVisible();
}
async function showPair(page,study,stat,catalog) {
  await openStudy(page,study); await page.getByLabel('配对指标').selectOption(stat.metric);
  await expect(page.getByLabel('基准场景')).toHaveValue('');
  const row=page.getByRole('table',{name:/场景等权总体/}).getByRole('row')
    .filter({hasText:`${policyLabel(catalog,stat.policy_id)} − ${policyLabel(catalog,stat.baseline_id)}`})
    .filter({hasText:`${stat.variant} − ${stat.baseline_variant}`});
  await expect(row.getByRole('cell').nth(0)).toHaveText(`${stat.n} / ${stat.expected_n}`);
  await expect(row.getByRole('cell').nth(1)).toHaveText(measure(stat.absolute_diff));
  await expect(row.getByRole('cell').nth(2)).toHaveText(interval(stat.absolute_ci));
  await row.scrollIntoViewIfNeeded();
}
async function research(page,proof) {
  const {paper,ablation,primary,removal,catalog}=proof;
  await showPair(page,paper,primary,catalog); const g=paper.summary.gates;
  await expect(page.getByText(`总体结论：${statusText(g.status)}`,{exact:true})).toBeVisible();
  await page.getByText(`总体结论：${statusText(g.status)}`,{exact:true}).scrollIntoViewIfNeeded();
  const weak=Object.entries(g.criteria).find(([,v])=>v.status==='failed') ?? Object.entries(g.criteria).find(([,v])=>v.status!=='passed');
  if (weak) {
    const row=page.getByRole('table').filter({has:page.getByRole('columnheader',{name:'判定',exact:true})}).getByRole('row').filter({has:page.getByRole('rowheader',{name:metricLabels[weak[0]],exact:true})});
    await expect(row.getByRole('cell').last()).toHaveText(statusText(weak[1].status));
    await row.scrollIntoViewIfNeeded();
  }
  const continuity = g.critical_continuity_improved == null ? '不可判定' : g.critical_continuity_improved ? '满足严格改善条件' : '未证实';
  await expect(page.getByText(`关键连续性改善：${continuity}`,{exact:false})).toBeVisible();
  await showPair(page,ablation,removal,catalog);
  return {paper_id:paper.bid,paper_summary_sha256:paper.manifest.summary_artifacts.summary.sha256,paper_pair:primary,verdict:g.status,
    limitation:weak?{metric:weak[0],...weak[1]}:{scope:`关键连续性改善：${continuity}`},ablation_id:ablation.bid,ablation_summary_sha256:ablation.manifest.summary_artifacts.summary.sha256,ablation_pair:removal};
}
async function download(page,name,path) {
  const [dl]=await Promise.all([page.waitForEvent('download'),page.getByRole('link',{name,exact:true}).click()]);
  await dl.saveAs(path); assert.equal(await dl.failure(),null);
}
// Extract ONLY real, stored regular files named in this live run's local manifest.
// Require the published size and unique path before opening each new output file.
const extract=String.raw`import json,re,stat,sys,shutil,zipfile
from pathlib import Path
archive,root,out=map(Path,sys.argv[1:]); root=root.resolve(strict=True); out.mkdir()
manifest=json.loads((root/'manifest.json').read_bytes())
allowed={'manifest.json',*(a['path'] for a in manifest['artifacts'].values())}
with zipfile.ZipFile(archive) as z:
    if len(z.infolist())!=len(allowed) or set(z.namelist())!=allowed: raise ValueError('Unexpected ZIP members')
    for f in z.infolist():
        name=f.filename; src=root/name
        if (not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*',p) for p in name.split('/')) or src.resolve(strict=True)!=src or not src.is_file() or
            f.compress_type!=zipfile.ZIP_STORED or f.file_size!=src.stat().st_size or stat.S_IFMT(f.external_attr>>16) not in (0,stat.S_IFREG)): raise ValueError('Invalid ZIP member')
        dst=out/name; dst.parent.mkdir(parents=True,exist_ok=True)
        with z.open(f) as r,dst.open('xb') as w: shutil.copyfileobj(r,w)`;
async function exportsAndVerify(page,run,tmp) {
  await page.goto(`/runs/${run.runId}`); await page.getByRole('tab',{name:'数据导出'}).click();
  const cfg=join(tmp,'resolved-config.json'),zip=join(tmp,'run.zip'),out=join(tmp,'extracted'),published=join(store,'runs',run.runId);
  await download(page,'已解析配置（JSON）',cfg); await download(page,'下载完整 ZIP',zip);
  const config=await json(cfg),m=await json(join(published,'manifest.json'));
  for (const [k,v] of Object.entries(inputs).filter(([k])=>k!=='terminal_count')) assert.equal(config[k],v);
  assert.deepEqual([config.terminals.length,config.planning.budget_mode,config.scenario.gateway_id,config.scenario.start_fraction*60,config.scenario.end_fraction*60],[8,'interactive','GW-North',24,36]);
  assert.equal(m.run_id,run.runId); assert.equal(m.status,'succeeded'); sameIds(m.policy_ids,policies);
  const config_sha256=await fileHash(cfg); assert.equal(config_sha256,m.artifacts.config.sha256);
  await uv('python','-c',extract,zip,published,out);
  assert.equal(await fileHash(join(out,'manifest.json')),await fileHash(join(published,'manifest.json')));
  const verified=JSON.parse(await uv('paph','replay',out,'--verify'));
  assert.deepEqual(verified,{kind:'run',status:'succeeded',verified:true,rerun:false,run_count:1,policy_count:3});
  return {zip_sha256:await fileHash(zip),config_sha256,verified};
}

let browser,tmp;
try {
  // Existing evidence is never replaced, nor is a new task submitted if output already exists.
  try { await lstat(output); throw new Error('Rehearsal output exists; choose a fresh destination'); } catch(e) { if(e.code!=='ENOENT') throw e; }
  await access(dirname(output));
  let proof,page,run,result; const errors=[];
  await stage('模型、种子与参数',async()=>{
    proof=await preflight();
    browser=await chromium.launch({timeout:remaining()});
    abort.addEventListener('abort',()=>{void browser?.close().catch(()=>{});},{once:true});
    const context=await browser.newContext({baseURL:base.href,viewport:{width:1440,height:900},acceptDownloads:true});
    await context.route('**/*',r=>local(new URL(r.request().url()))?r.continue():r.abort('blockedbyclient'));
    page=await context.newPage(); page.setDefaultTimeout(15000); page.on('pageerror',e=>errors.push(e.message));
    tmp=await mkdtemp(join(tmpdir(),'paph-rehearsal-'));
    return setup(page,proof);
  });
  await stage('前端提交与真实进度',async()=>{run=await launchRun(page,proof); return run.details;});
  await stage('事件窗回放与容量账本',()=>replay(page,run,proof));
  await stage('主实验判据与公平性消融',()=>research(page,proof));
  await stage('导出与离线轨迹校验',async()=>{result=await exportsAndVerify(page,run,tmp); return {verified:result.verified.verified};});
  assert.deepEqual(errors,[]); await browser.close(); browser=null;
  remaining(); const record={schema_version:1,run_id:run.runId,fixture_run_id:proof.fixtureId,paper_id:proof.paper.bid,ablation_id:proof.ablation.bid,
    policy_ids:policies,wall_s:wall(),limit_s,started_utc,completed_utc:new Date().toISOString(),steps,...result};
  // Publish atomically, without clobbering another rehearsal. Only the successful record escapes tmp.
  const staging=await mkdtemp(join(dirname(output),'.rehearsal-'));
  try { const file=join(staging,'record.json'); await writeFile(file,JSON.stringify(record,null,2)+'\n',{flag:'wx'}); remaining(); await link(file,output); }
  finally { await rm(staging,{recursive:true,force:true}); }
  console.log(JSON.stringify(record));
} finally {
  await browser?.close(); if(tmp) await rm(tmp,{recursive:true,force:true});
}
