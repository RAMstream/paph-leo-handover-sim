// Rephotograph a published run. No submission, cancellation, download or rehearsal.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { lstat, mkdtemp, readFile, readdir, realpath, rename, rm, writeFile } from 'node:fs/promises';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { parseArgs } from 'node:util';
import { chromium, expect } from '@playwright/test';
import { captureImage } from './capture-image.mjs';

const options = ['url', 'store', 'source-ui', 'output'];
const {values} = parseArgs({options: Object.fromEntries(options.map(key => [key, {type: 'string'}]))});
assert(options.every(key => values[key]), 'Usage: capture-report.mjs --url URL --store PATH --source-ui PATH --output NEW_DIR');
const base = new URL(values.url);
assert(['http:', 'https:'].includes(base.protocol) && ['127.0.0.1', '[::1]', 'localhost'].includes(base.hostname)
  && base.href === base.origin + '/', 'Expected a loopback HTTP origin without path, query or credentials');

const within = (root, path) => {
  const rel = relative(root, path);
  return rel !== '..' && !rel.startsWith('..' + sep) && !isAbsolute(rel);
};
async function member(root, name) {
  assert(typeof name === 'string' && !isAbsolute(name) && !name.includes('\\') &&
    name.split('/').every(p => p && p !== '.' && p !== '..'), 'Invalid relative manifest path');
  const path = await realpath(join(root, name));
  assert(within(root, path), 'Manifest escapes selected root');
  return path;
}
async function absent(path) {
  try { await lstat(path); } catch (error) { if (error.code === 'ENOENT') return; throw error; }
  throw new Error(`Output exists; choose a new directory: ${path}`);
}
async function binding(store, source, role) {
  const field = `${role}_manifest`, id = source[`${role}_id`];
  assert.match(id, /^[A-Za-z0-9][A-Za-z0-9_.-]*$/);
  let names;
  if (field in source) names = [source[field]];
  else if (role === 'run') names = [`runs/${id}/manifest.json`];
  else {
    const dirs = await readdir(await member(store, 'benchmarks'), {withFileTypes: true});
    names = dirs.filter(d => d.isDirectory() && !d.name.startsWith('.')).map(d => `benchmarks/${d.name}/manifest.json`);
  }
  const hits = [];
  for (const name of names) {
    let path;
    try { path = await member(store, name); } catch (error) {
      if (role === 'benchmark' && !(field in source) && error.code === 'ENOENT') continue;
      throw error;
    }
    const bytes = await readFile(path), doc = JSON.parse(bytes);
    if (doc[`${role}_id`] !== id) continue;
    assert(doc.schema_version === 2 && doc.kind === role && doc.status === 'succeeded', `Not a succeeded ${role}`);
    if (role === 'run') assert(doc.policy_ids.includes(source.policy_id) && doc.policies[source.policy_id]?.status === 'succeeded', 'No published policy in run');
    else assert.equal(doc.profile, 'smoke', 'Report UI proof requires the bound smoke benchmark');
    const digest = createHash('sha256').update(bytes).digest('hex');
    if (field + '_sha256' in source) assert.equal(digest, source[field + '_sha256'], `Wrong ${role} manifest hash`);
    hits.push({[field]: relative(store, path).split(sep).join('/'), [field + '_sha256']: digest});
  }
  assert.equal(hits.length, 1, `Expected one bound ${role} manifest for ${id}`);
  return hits[0];
}

async function shoot(page, stage, source, errors) {
  const {run_id, policy_id, benchmark_id} = source;
  const images = {};
  async function shot(key, identity) {
    await page.evaluate(() => document.fonts.ready.then(() => undefined));
    // A viewport change precedes the chart's ResizeObserver notification.
    await expect.poll(() => page.locator('.rs-chart').evaluateAll(charts => charts.every(chart => {
      const svg = chart.querySelector('svg');
      return svg && Number(svg.getAttribute('width')) === chart.clientWidth && Number(svg.getAttribute('height')) === chart.clientHeight;
    })), {message: `${key}: SVG charts must fit the current viewport`}).toBe(true);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert(overflow <= 1, `${key}: whole-page overflow of ${overflow} px`);
    assert.deepEqual(errors, [], key);
    images[key] = await captureImage(page, stage, key, identity);
  }
  const size = (width, height) => page.setViewportSize({width, height});
  const top = () => page.evaluate(() => window.scrollTo(0, 0));
  await page.goto('/');
  await expect(page.getByRole('heading', {name: '研究概览'})).toBeVisible();
  for (const name of ['近期任务', '基准实验']) await expect(page.getByRole('region', {name, exact: true}).getByRole('table')).toBeVisible();
  await shot('overview');
  const tip = page.getByRole('tooltip');
  await page.getByRole('button', {name:'模型边界说明'}).hover();
  await expect(tip).toContainText('轨道来自合成星座或冻结 TLE');
  await expect(tip).toBeInViewport({ratio: 1});
  await shot('overview_tooltip');
  await page.getByRole('heading', {name:'研究概览'}).hover();
  await expect(tip).toHaveCount(0);
  await size(390, 844);
  // A table can fit the viewport even when a fixed-height row overlaps the next record.
  for (const name of ['近期任务', '基准实验']) {
    const table = page.getByRole('region', {name, exact: true}).getByRole('table');
    const contained = await table.locator('tbody tr').evaluateAll(rows => rows.length > 0 && rows.every(row => {
      const box = row.getBoundingClientRect();
      return [...row.cells].every(cell => {
        const rect = cell.getBoundingClientRect();
        return rect.top >= box.top - 1 && rect.bottom <= box.bottom + 1 && rect.left >= -1 && rect.right <= document.documentElement.clientWidth + 1;
      });
    }));
    assert(contained, `${name}: narrow-screen cells must fit their record and the viewport`);
  }
  await shot('overview_390');
  await page.getByRole('button', {name: '打开主导航'}).click();
  await page.getByRole('navigation', {name: '主导航'}).getByRole('link', {name: '新建实验'}).click();
  await page.getByLabel('实验场景').selectOption('tiny');
  await expect(page.getByLabel('轨道数据集')).toHaveValue('fixture');
  await expect(tip).toHaveCount(0);
  await expect(page.getByText(/两颗测试星；含共享容量竞争/)).toBeHidden();
  await expect(page.getByText(/本场景用于功能验证/)).toBeHidden();
  await expect(page.getByLabel('模拟时长', {exact: true})).toHaveAccessibleDescription(/步长/);
  await top();
  await shot('create_390');

  await size(1440, 900);
  await page.goto(`/benchmarks/${encodeURIComponent(benchmark_id)}`);
  await expect(page.getByText(benchmark_id, {exact: true})).toBeVisible();
  await expect(page.getByText('仅功能验证', {exact: true})).toBeVisible();
  await page.getByLabel('基准场景').selectOption('tiny');
  await page.getByLabel('终端规模').selectOption('2');
  await page.getByLabel('配对指标').selectOption('p10_satisfaction');
  await expect(page.getByRole('cell', {name: '2 / 2', exact: true}).first()).toBeVisible();
  await top();
  await shot('benchmark', {benchmark_id});

  await page.goto(`/runs/${encodeURIComponent(run_id)}`);
  await expect(page.getByText(run_id, {exact: true})).toBeVisible();
  await page.getByRole('tab', {name: '切换回放'}).click();
  await page.getByLabel('回放策略').selectOption(policy_id);
  await page.getByLabel('回放终端（UE）').selectOption('UE-001');
  await page.getByRole('button', {name: '定位确认失败'}).click();
  await expect(page.getByText(/已定位事件.*confirm_failed.*UE-001/)).toBeVisible();
  await expect(page.getByRole('slider', {name: '模拟时间（s）'})).toHaveValue('0.5');
  const frame = page.getByRole('heading', {name: /^关联拓扑 · 已记录帧 0\.50* s$/});
  await expect(frame).toBeVisible();
  const cells = page.getByRole('row').filter({has: page.getByRole('rowheader', {name: 'site-01 / UE-001', exact: true})}).getByRole('cell');
  await expect(cells.nth(0)).toHaveText('未接入');
  await expect(cells.nth(1)).toContainText('GW-East');
  await expect(cells.nth(2)).toHaveText(/^1(?:\.0+)?$/);
  const north = page.getByRole('table', {name: '网关馈电（bit）'}).getByRole('row').filter({hasText: 'GW-North'});
  await expect(north.getByRole('cell').last()).toHaveText('0');
  for (const [width, height] of [[1440,900], [1280,720], [1000,800], [390,844]]) {
    await size(width, height);
    await frame.evaluate(el => el.scrollIntoView({block: 'start'}));
    await shot(`replay_${width}`, {run_id, policy_id, terminal_id: 'UE-001', time_s: 0.5});
  }
  return images;
}

async function main() {
  const outputPath = resolve(values.output);
  await absent(outputPath);
  const parent = await realpath(dirname(outputPath)), output = join(parent, basename(outputPath));
  const store = await realpath(resolve(values.store)), ui = await realpath(resolve(values['source-ui']));
  assert(![ui, join(store, 'runs'), join(store, 'benchmarks'), join(store, 'calibration')].some(root => within(root, output)), 'Output must be outside all input publications');
  const source = JSON.parse(await readFile(await member(ui, 'manifest.json'), 'utf8'));
  assert.equal(source.schema_version, 1);
  const {run_id, benchmark_id, policy_id} = source;
  assert.equal(source.images.replay_1440.run_id ?? run_id, run_id);
  assert.equal(source.images.replay_1440.policy_id ?? policy_id, policy_id);
  assert.equal(source.images.benchmark.benchmark_id ?? benchmark_id, benchmark_id);
  const run = await binding(store, source, 'run'), benchmark = await binding(store, source, 'benchmark');
  const stage = await mkdtemp(join(parent, `.${basename(output)}-`));
  let browser;
  try {
    browser = await chromium.launch();
    const context = await browser.newContext({baseURL: base.href, viewport: {width: 1440, height: 900}, acceptDownloads: false, serviceWorkers: 'block'});
    const errors = [];
    await context.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== base.origin || !['GET','HEAD'].includes(req.method())) {
        errors.push(`Blocked ${req.method()} ${url.origin}${url.pathname}`);
        return route.abort('blockedbyclient');
      }
      // Chromium need not call the route handler again for a redirected request.
      // Fetch one hop only; never hand a redirect back to the browser to follow.
      const response = await route.fetch({maxRedirects: 0}).catch(error => {
        errors.push(error.message);
        return null;
      });
      if (!response) return route.abort('failed');
      try {
        const status = response.status();
        if (status >= 300 && status < 400 && status !== 304) {
          errors.push(`Blocked HTTP ${status} from ${url.pathname}`);
          await route.abort('blockedbyresponse');
        } else {
          await route.fulfill({response});
        }
      } finally {
        await response.dispose();
      }
    });
    // Vite's HMR socket is not a data source; do not connect it (or any other socket) to a server.
    await context.routeWebSocket('**/*', ws => {
      if (new URL(ws.url()).host !== base.host) errors.push('Blocked external WebSocket');
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
    page.on('download', () => errors.push('Unexpected download'));
    const images = await shoot(page, stage, source, errors);
    assert.deepEqual(errors, []);
    await browser.close();
    browser = null;
    await writeFile(join(stage, 'manifest.json'), JSON.stringify({schema_version: 1,
      source: 'Playwright Chromium · read-only HTTP API/Vite · existing publications', observed_utc: new Date().toISOString(),
      run_id, policy_id, benchmark_id, ...run, ...benchmark, images}, null, 2) + '\n', {flag: 'wx'});
    await absent(output);
    await rename(stage, output);
    console.log(output);
  } finally {
    try { await browser?.close(); } finally { await rm(stage, {recursive: true, force: true}); }
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
