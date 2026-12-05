import {execFile} from 'node:child_process';
import {createHash} from 'node:crypto';
import {access, link, mkdir, mkdtemp, readFile, realpath, rm, unlink, writeFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {dirname, extname, isAbsolute, join, relative, resolve, sep} from 'node:path';
import {fileURLToPath} from 'node:url';
import {parseArgs, promisify} from 'node:util';
import {narrative, readView} from './evidence.mjs';
import {render, theme} from './slides.mjs';

const run = promisify(execFile), require = createRequire(import.meta.url);
const here = dirname(fileURLToPath(import.meta.url));
const pinned = 'e4bb5d960d87126ff3b3a8af1a104b7db67560ba';
const duration = [40, 60, 90, 75, 75, 90, 60, 90, 90, 50];

function options() {
  const {values} = parseArgs({options: Object.fromEntries(['benchmark', 'output', 'project', 'ui', 'timing-followup'].map(k => [k, {type: 'string'}]))});
  if (!values.output || !values.benchmark) throw new Error('Usage: build.mjs --benchmark ABS_ROOT --output ABS_FILE.pptx [--project ABS_ROOT] [--ui ABS_DIR] [--timing-followup ABS_JSON]');
  for (const [k, path] of Object.entries(values)) if (!isAbsolute(path)) throw new Error(`--${k} must be absolute`);
  if (extname(values.output).toLowerCase() !== '.pptx') throw new Error('--output must be a .pptx file');
  return {project: dirname(here), ui: join(dirname(values.benchmark), 'ui'), ...values};
}
function python(project) {
  const exe = process.env.PAPH_PYTHON;
  const prefix = exe ? [] : ['run', '--frozen', '--offline', '--project', project, 'python'];
  return async args => {
    try { return (await run(exe || 'uv', [...prefix, ...args], {cwd: project, encoding: 'utf8', maxBuffer: 128 * 1024 * 1024})).stdout; }
    catch (error) { throw new Error(`Materials Python command failed: ${error.stderr?.trim() || error.message}`, {cause: error}); }
  };
}
async function pinnedTheme(project) {
  const tail = join('anthropic-skills', pinned, 'skills', 'pptx', 'scripts', 'apply_theme.js');
  for (const root of ['tools', '.tools']) {
    const file = join(project, root, tail);
    try { await access(file); } catch (err) { if (err.code === 'ENOENT') continue; throw err; }
    return require(file).applyTheme;
  }
  throw new Error(`Pinned offline pptx theme helper not found: tools/${tail}`);
}
async function readScreenshot(e, ui) {
  const entry = e.ui.images.replay_1440;
  const root = await realpath(ui), target = await realpath(resolve(root, entry.path)), rel = relative(root, target);
  if (isAbsolute(entry.path) || rel === '..' || rel.startsWith('..' + sep) || isAbsolute(rel)) throw new Error('Screenshot escapes verified UI directory');
  const png = await readFile(target);
  if (createHash('sha256').update(png).digest('hex') !== entry.sha256 || png.length < 24 ||
      !png.subarray(0, 8).equals(Buffer.from('89504e470d0a1a0a', 'hex')) || png.toString('ascii', 12, 16) !== 'IHDR' ||
      png.readUInt32BE(16) !== entry.width || png.readUInt32BE(20) !== entry.height) throw new Error('Verified UI replay screenshot changed or is not the registered PNG');
  return {width: entry.width, height: entry.height, data: 'image/png;base64,' + png.toString('base64')};
}
function evidenceIds(e, facts) {
  const {paper, ablation, scaling, tle} = facts.citations;
  const research = 'src/paph/resources/configs/benchmarks/study.yaml';
  const oracle = 'tests/test_coordinated.py::test_restricted_milp_matches_exhaustive_three_level_oracle';
  const refs = e.references.map(r => `${r.id}:${r.version}（${r.status === 'available' ? r.section : '原文未取得'}）`).join('；');
  const timing = e.timing_followup ? `；完整复测 ${e.timing_followup.cloud_manifest.path}（SHA-256 ${e.timing_followup.cloud_manifest.sha256}）；笔记本断点 ${e.timing_followup.laptop_context.path}（SHA-256 ${e.timing_followup.laptop_context.sha256}）` : '';
  return [
    `${research} / paper；模型：src/paph/simulation/types.py`,
    'src/paph/environment/orbit.py；src/paph/execution/scheduler.py；src/paph/resources/configs/base.yaml',
    `references/manifest.json：${refs}`, `${oracle}；同文件 test_mbb_swap_rejects_overlap_even_when_new_steady_state_fits`,
    'src/paph/simulation/engine.py；src/paph/execution/admission.py；src/paph/execution/handover.py',
    `src/paph/planning/paths.py；src/paph/planning/coordinated.py；paper/calibration/selection.json SHA-256 ${e.profiles.paper.manifest.selection_hash}`,
    `${research}；${paper}；selection.json：strongest_baseline 与 policies`,
    `${paper}；summary_artifacts.summary → statistics[overall, main, risk_aware_mpc − ${e.selection.strongest_baseline}]；gates.criteria`,
    `${ablation}（reference 与三个规划变体）；${scaling}（decision_ms, U=8/64, H=6, K=4）；${tle}（phase_0, phase_5400）；paper/cases/hotspot-3001-main/policies/risk_aware_mpc/summary.json${timing}`,
    `${paper}；ui/manifest.json：replay_1440，SHA-256 ${e.ui.images.replay_1440.sha256}；run ${e.ui.run_id}，policy ${e.ui.policy_id}`,
    `${oracle}；src/paph/environment/traffic.py；src/paph/execution/scheduler.py`,
    `${paper} / statistics：scope=scenario；${ablation}：execution_mbb − execution_bbm；src/paph/benchmark/statistics.py`,
    `${paper}；${tle}；src/paph/simulation/artifacts.py；README.md`,
    `references/manifest.json；references/papers.bib；${refs}`,
  ];
}
function readStory(md, e, facts) {
  const headers = [...md.matchAll(/^## (\d{2}) \| (\d+|Q&A) \| (.+)$/gm)];
  if (headers.length !== 14) throw new Error('The talk requires ten main and four appendix slides');
  const expand = text => text.replace(/\{\{(\w+)\}\}/g, (_, key) => {
    if (typeof facts[key] !== 'string') throw new Error(`Unknown narrative evidence field: ${key}`);
    return facts[key];
  });
  const ids = evidenceIds(e, facts);
  let elapsed = 0;
  return headers.map((h, i) => {
    if (+h[1] !== i + 1 || h[2] !== String(duration[i] ?? 'Q&A')) throw new Error(`Bad slide sequence or duration: ${h[0]}`);
    const title = expand(h[3]);
    const body = expand(md.slice(h.index + h[0].length, headers[i + 1]?.index ?? md.length).trim());
    if (!body || /\{\{|\}\}/.test(title + body)) throw new Error(`Unresolved story: ${h[1]}`);
    const clock = n => `${Math.floor(n / 60)}:${String(n % 60).padStart(2, '0')}`;
    const start = elapsed;
    elapsed += duration[i] ?? 0;
    const timing = i < 10 ? `预计 ${duration[i]} 秒｜${clock(start)}–${clock(elapsed)}` : '问答备用';
    return {id: i + 1, title, notes: `${timing}\n\n${body}\n\n证据：${ids[i]}`};
  });
}
async function main() {
  const paths = options(), py = python(paths.project);
  // There is exactly one publication entrance: use the shared verifier, not cached presentation JSON.
  const e = JSON.parse(await py(['-m', 'paph.materials.evidence', '--benchmark', paths.benchmark, '--project', paths.project, '--ui', paths.ui,
    ...(paths['timing-followup'] ? ['--timing-followup', paths['timing-followup']] : [])]));
  const view = readView(e), facts = narrative(view);
  const [applyTheme, image, manuscript] = await Promise.all([pinnedTheme(paths.project), readScreenshot(e, paths.ui), readFile(join(here, 'story.md'), 'utf8')]);
  const pages = readStory(manuscript, e, facts);
  const PptxGenJS = require('pptxgenjs'), pres = new PptxGenJS();
  const charts = render(pres, view, pages, image);
  const parent = dirname(paths.output);
  await mkdir(parent, {recursive: true});
  const stage = await mkdtemp(join(parent, '.deck-'));
  try {
    const deck = join(stage, 'deck.pptx'), talk = join(stage, 'talk.md'), spec = join(stage, 'chart-spec.json');
    await pres.writeFile({fileName: deck, compression: true});
    await applyTheme(deck, theme);
    await writeFile(spec, JSON.stringify({charts, headFontFace: theme.headFontFace, bodyFontFace: theme.bodyFontFace}));
    await py([join(here, 'finish_ooxml.py'), deck, spec]);
    await writeFile(talk, '# 多终端容量竞争下的星地切换｜讲稿\n\n时间安排：主讲 720 秒；演示 420 秒；提问 480 秒；缓冲 120 秒。\n\n' +
      pages.map(p => `## ${String(p.id).padStart(2, '0')}　${p.title}\n\n${p.notes.replace(/通过\*(?=\n)/g, '通过<sup>*</sup>').replace(/^\* 换算后：/gm, '\\* 换算后：')}\n`).join('\n'));
    const finalTalk = join(parent, 'talk.md');
    await link(talk, finalTalk); // Same filesystem. Never overwrite an earlier deck or speaker notes.
    try { await link(deck, paths.output); }
    catch (error) { await unlink(finalTalk); throw error; }
  } finally { await rm(stage, {recursive: true, force: true}); }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
