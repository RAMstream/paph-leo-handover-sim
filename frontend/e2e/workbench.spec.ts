import { expect, test, type Page } from '@playwright/test';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { captureImage } from './capture-image.mjs';

const exec = promisify(execFile);
const project = fileURLToPath(new URL('../../', import.meta.url));
const store = process.env.PAPH_E2E_STORE!;
const capture = process.env.PAPH_E2E_CAPTURE;
const live = Boolean(process.env.PAPH_E2E_LIVE_URL);
const images: Record<string, object> = {};
const finished: Record<string, string>[] = [];
const threads = { ...process.env, OMP_NUM_THREADS: '1', OPENBLAS_NUM_THREADS: '1', MKL_NUM_THREADS: '1' };
async function cli(...args: string[]) {
  return (await exec('uv', ['run', '--frozen', '--offline', ...args], { cwd: project, env: threads })).stdout;
}
async function image(page: Page, key: string, runId?: string, benchmarkId?: string) {
  if (!capture) return;
  images[key] = await captureImage(page, capture, key, {
    ...(runId ? {run_id: runId} : {}), ...(benchmarkId ? {benchmark_id: benchmarkId} : {}),
  });
}
async function newForm(page: Page) {
  await page.getByRole('navigation', { name: '主导航' }).getByRole('link', { name: '新建实验' }).click();
  await page.getByLabel('实验场景').selectOption('tiny');
  await expect(page.getByLabel('轨道数据集')).toHaveValue('fixture');
  const choices = page.getByRole('checkbox');
  for (const checkbox of await choices.all()) {
    const label = await checkbox.locator('..').innerText();
    await checkbox.setChecked(['strongest_signal', 'max_visible', 'risk_aware_mpc'].some(id => label.includes(id)));
  }
  await expect(page.getByRole('checkbox', { checked: true })).toHaveCount(3);
}
async function submit(page: Page) {
  const next = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/v1/runs');
  await page.getByRole('button', { name: '提交实验' }).click();
  const response = await next;
  expect(response.status(), await response.text()).toBe(202);
  const run = await response.json();
  await expect(page).toHaveURL(new RegExp(`/runs/${run.run_id}$`));
  return run.run_id as string;
}
async function saveDownload(page: Page, name: string, destination: string) {
  const pending = page.waitForEvent('download');
  await page.getByRole('link', { name, exact: true }).click();
  const download = await pending;
  await download.saveAs(destination);
  expect(await download.failure()).toBeNull();
}

test.describe.configure({ mode: 'serial' });
test.beforeAll(async () => { if (capture) { if (!live) throw new Error('Capture requires the explicitly selected live workbench'); await mkdir(capture); } });
test('信息浮窗支持鼠标移入、移出、Escape 和窄屏键盘导航，不推开正文', async ({ page }) => {
  test.skip(live, '空索引测试使用临时 store');
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto('/');
  await expect(page.getByText('暂无运行记录', {exact:true})).toBeVisible();
  await expect(page.getByText('暂无已发布的基准实验', {exact:true})).toBeVisible();
  const button = page.getByRole('button', {name: '模型边界说明'});
  const tip = page.getByRole('tooltip');
  const next = page.getByRole('main').getByRole('link', {name:'新建实验'});
  await expect(tip).toHaveCount(0);
  const before = await next.boundingBox();
  await button.hover();
  await expect(tip).toContainText('轨道来自合成星座或冻结 TLE');
  await expect(button).toHaveAccessibleDescription(/业务、天气和容量由模型设定/);
  expect(await next.boundingBox()).toEqual(before);
  await tip.hover();
  await expect(tip).toBeVisible();
  await page.getByRole('heading', {name:'研究概览'}).hover();
  await expect(tip).toHaveCount(0);
  await button.hover();
  await expect(tip).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(tip).toHaveCount(0);
  await page.mouse.move(0, 0);
  await page.setViewportSize({width: 390, height: 844});
  await page.getByRole('main').focus();
  await page.keyboard.press('Tab');
  await expect(button).toBeFocused();
  await expect(tip).toBeInViewport({ratio:1});
  await page.keyboard.press('Escape');
  await expect(tip).toHaveCount(0);
  await expect(button).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(next).toBeFocused();
  await page.keyboard.press('Tab');
  const bandwidth = page.getByRole('button', {name:'基准卫星带宽说明'});
  await expect(bandwidth).toBeFocused();
  await expect(tip).toContainText('网关馈电单独计量');
  await expect(tip).toBeInViewport({ratio:1});
  await page.keyboard.press('Tab');
  await expect(tip).toHaveCount(0);
  await page.getByRole('link', {name:'配置第一个实验'}).click();
  await expect(page.getByLabel('实验场景')).toBeVisible();
  await page.getByLabel('实验场景').selectOption('tiny');
  const orbit = page.getByRole('button', {name:'场景与轨道说明'});
  const scenarioText = page.getByText(/两颗测试星；含共享容量竞争/);
  const fixturePurpose = page.getByText(/本场景用于功能验证/);
  await expect(scenarioText).toBeHidden();
  await expect(fixturePurpose).toBeHidden();
  await expect(page.getByLabel('模拟时长', {exact:true})).toHaveAccessibleDescription(/步长 0\.5 s/);
  await orbit.focus();
  await expect(scenarioText).toBeInViewport();
  await expect(fixturePurpose).toBeInViewport();
  await page.getByLabel('实验场景').selectOption('nominal');
  await expect(scenarioText).toBeHidden();
  await expect(fixturePurpose).toBeHidden();
  await orbit.focus();
  await expect(tip).toContainText('终端轮流分布在四个站点');
  await orbit.press('Escape');
  await expect(tip).toHaveCount(0);
  const conditions = page.getByRole('button', {name:'实验条件说明'});
  await conditions.focus();
  await expect(tip).toContainText('各策略共享同一组外生输入');
  await expect(tip).toBeInViewport({ratio:1});
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
});

test.describe('无悬停的触屏', () => {
  test.use({hasTouch:true, viewport:{width:390,height:844}});
  test('点按 ⓘ 查看浮窗，再点图标或正文关闭', async ({page}) => {
    await page.goto('/');
    const button = page.getByRole('button', {name:'模型边界说明'});
    const tip = page.getByRole('tooltip');
    await expect(tip).toHaveCount(0);
    await button.tap();
    await expect(tip).toContainText('轨道来自合成星座或冻结 TLE');
    await expect(tip).toBeInViewport({ratio:1});
    await button.tap();
    await expect(tip).toHaveCount(0);
    await button.tap();
    await expect(tip).toBeVisible();
    await page.getByRole('heading', {name:'研究概览'}).tap();
    await expect(tip).toHaveCount(0);
  });
});
for (const [width, height] of [[1440, 900], [1280, 720]]) {
  test(`已发布轨迹、失败确认、取消及 CLI 索引 ${width}×${height}`, async ({ page }, info) => {
    await page.setViewportSize({ width, height });
    const errors: string[] = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.goto('/');
    await expect(page.getByRole('heading', { name: '研究概览' })).toBeVisible();
    await expect(page.getByRole('heading', { name: '基准实验' })).toBeVisible();
    if (capture && width === 1440) {
      const published = JSON.parse(await readFile(join(store, 'benchmarks', 'smoke', 'manifest.json'), 'utf8'));
      await expect(page.getByRole('link', {name: published.benchmark_id, exact: true})).toBeVisible();
      await image(page, 'overview');
    }
    await newForm(page);
    await page.getByLabel('终端数', {exact: true}).fill('65');
    await page.getByRole('button', {name:'提交实验'}).click();
    await expect(page.getByLabel('终端数', {exact: true})).toHaveAttribute('aria-invalid', 'true');
    await page.getByLabel('终端数', {exact: true}).fill('2');
    await page.getByLabel('模拟时长', {exact: true}).fill('20');
    await page.getByLabel('规划窗口 H').fill('2');
    await page.getByLabel('候选上限 K').fill('2');
    await page.getByLabel('随机种子').fill('1');
    const runId = await submit(page);
    await expect(page.getByRole('tab', {name:'指标概览'})).toBeVisible();
    await page.reload();
    const metrics = page.getByRole('tab', {name:'指标概览'});
    await metrics.focus();
    await page.keyboard.press('ArrowRight');
    await expect(page.getByRole('tab', {name:'切换回放'})).toHaveAttribute('aria-selected','true');
    await page.getByLabel('回放策略').selectOption('strongest_signal');
    await page.getByLabel('回放站点').selectOption('site-02');
    await expect(page.getByLabel('回放终端（UE）')).toHaveValue('UE-002');
    await page.getByLabel('回放站点').selectOption('');
    await page.getByLabel('回放终端（UE）').selectOption('UE-001');
    const slider = page.getByRole('slider', {name:'模拟时间（s）'});
    await page.getByLabel('播放倍速').selectOption('4');
    await page.getByRole('button', {name:'播放',exact:true}).click();
    await expect.poll(async () => Number(await slider.inputValue())).toBeGreaterThan(0);
    await page.getByRole('button', {name:'暂停',exact:true}).click();
    await page.getByLabel('播放倍速').selectOption('0.5');
    await slider.scrollIntoViewIfNeeded();
    const box = (await slider.boundingBox())!;
    const middle = box.y + box.height / 2;
    await page.mouse.move(box.x + box.width * .10, middle); await page.mouse.down();
    await page.mouse.move(box.x + box.width * .75, middle, { steps: 4 }); await page.mouse.up();
    await expect.poll(async () => Number(await slider.inputValue())).toBeGreaterThan(10);
    await page.getByRole('button', {name:'定位确认失败'}).click();
    await expect(page.getByText(/已定位事件.*confirm_failed.*UE-001/)).toBeVisible();
    await expect(slider).toHaveValue('0.5');
    const frameHeading = page.getByRole('heading', {name:/关联拓扑 · 已记录帧 0\.5(?:0+)? s/});
    await expect(frameHeading).toBeVisible();
    const apiFrame = (await (await page.request.get(`/api/v1/runs/${runId}/trace`, {params:{policy_id:'strongest_signal',terminal_id:'UE-001',from_s:.5,to_s:1,at_s:.5,max_points:1}})).json()).frame;
    expect(apiFrame.terminals).toHaveLength(1);
    expect(apiFrame.terminals[0].active).toBeNull();
    const userRow = page.getByRole('row').filter({has:page.getByRole('rowheader', {name:'site-01 / UE-001'})});
    await expect(userRow).toContainText(apiFrame.terminals[0].pending.gateway_id);
    const north = page.getByRole('table', { name: '网关馈电（bit）' }).getByRole('row').filter({hasText:'GW-North'});
    const budget = apiFrame.gateways.find((g: {id:string})=>g.id==='GW-North').budget_bits;
    expect(budget).toBe(0);
    await expect(north.getByRole('cell').last()).toHaveText(String(budget));
    await frameHeading.evaluate(el=>el.scrollIntoView({block:'start'}));
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width+1);
    await image(page, `replay_${width}`, runId);
    await page.getByRole('tab', {name:'数据导出'}).click();
    const configPath = info.outputPath('resolved-config.json'), zip = info.outputPath('run.zip');
    await saveDownload(page, '已解析配置（JSON）', configPath);
    expect(JSON.parse(await readFile(configPath,'utf8'))).toMatchObject({scenario_id:'tiny',seed:1,duration_s:20,planning:{budget_mode:'interactive'}});
    await saveDownload(page, '下载完整 ZIP', zip);
    const unpacked = info.outputPath('unpacked');
    await cli('python','-m','zipfile','-e',zip,unpacked);
    const verified = JSON.parse(await cli('paph','replay',unpacked,'--verify'));
    expect(verified).toMatchObject({verified:true,policy_count:3,status:'succeeded'});
    await newForm(page);
    await page.getByLabel('模拟时长', {exact:true}).fill('900');
    await page.getByLabel('终端数', {exact:true}).fill('16');
    const cancelledId = await submit(page);
    await page.getByRole('button', {name:'取消任务'}).click();
    await expect(page.getByRole('heading', {name:'任务已取消'})).toBeVisible();
    expect((await page.request.get(`/api/v1/runs/${cancelledId}/summary`)).status()).toBe(409);
    await page.getByRole('navigation', {name:'主导航'}).getByRole('link', {name:'研究概览'}).click();
    const benchmark = resolve(store, 'benchmarks', live ? 'smoke' : `smoke-${width}`);
    if (!live) await cli('paph','benchmark','--profile','smoke','--output',benchmark);
    const meta = JSON.parse(await readFile(join(benchmark,'manifest.json'),'utf8'));
    await page.getByRole('button', {name:'刷新基准实验'}).click();
    await page.getByRole('link', {name:meta.benchmark_id,exact:true}).click();
    const h = page.getByRole('heading', {name:'配对差与置信区间'});
    await expect(h).toBeVisible();
    await page.getByLabel('基准场景').selectOption('tiny'); await page.getByLabel('终端规模').selectOption('2');
    await page.getByLabel('配对指标').selectOption('p10_satisfaction');
    await expect(page.getByRole('columnheader', {name:'绝对差 95% CI'})).toBeVisible();
    await expect(page.getByRole('cell', {name:'2 / 2',exact:true}).first()).toBeVisible();
    await expect(page.getByText('仅功能验证', {exact:true})).toBeVisible();
    const method = page.getByRole('button', {name:'配对统计方法与指标定义'});
    const resampling = page.getByText(/按外生种子块重采样/);
    await expect(resampling).toBeHidden();
    await method.hover();
    await expect(page.getByRole('tooltip')).toContainText('按外生种子块重采样');
    await page.keyboard.press('Escape');
    await expect(resampling).toBeHidden();
    await h.evaluate(el=>el.scrollIntoView({block:'start'}));
    if (width===1440) await image(page,'benchmark',undefined,meta.benchmark_id);
    const csv = info.outputPath('statistics.csv'); await saveDownload(page,'配对统计（CSV）',csv);
    expect(createHash('sha256').update(await readFile(csv)).digest('hex')).toBe(meta.summary_artifacts.statistics.sha256);
    expect(errors).toEqual([]);
    finished.push({run_id:runId,cancelled_id:cancelledId,benchmark_id:meta.benchmark_id});
  });
}
test('窄屏主导航可用键盘关闭、切换页面并定位到基准索引', async ({ page }) => {
  await page.setViewportSize({width: 390, height: 844});
  await page.goto('/');
  await expect(page.getByRole('heading', {name: '近期任务'})).toBeVisible();
  const toggle = page.locator('#navigation-toggle');
  const nav = page.getByRole('navigation', {name: '主导航'});
  await toggle.press('Space');
  await nav.getByRole('link', {name: '新建实验'}).press('Escape');
  await expect(toggle).toBeFocused();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.press('Enter');
  await nav.getByRole('link', {name: '新建实验'}).press('Enter');
  await expect(page.getByLabel('实验场景')).toBeVisible();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.press('Enter');
  await nav.getByRole('link', {name: '基准实验'}).press('Enter');
  await expect(page).toHaveURL(/\/#benchmarks$/);
  await expect(page.getByRole('region', {name: '基准实验'})).toBeFocused();
});
test.afterAll(async () => {
  if (!capture || finished.length !== 2) return;
  await writeFile(join(capture,'manifest.json'), JSON.stringify({schema_version:1,source:'Playwright Chromium · actual HTTP API/Vite',observed_utc:new Date().toISOString(),run_id:finished[0].run_id,policy_id:'strongest_signal',benchmark_id:finished[0].benchmark_id,viewports:finished,images},null,2)+'\n',{flag:'wx'});
});
