import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

if (process.env.PAPH_E2E_LIVE_URL && !process.env.PAPH_E2E_STORE) throw new Error('Set the live store explicitly');
const temporary = process.env.PAPH_E2E_STORE ? null : await mkdtemp(join(tmpdir(), 'paph-browser-'));
try {
  const child = spawn('playwright', ['test', ...process.argv.slice(2)], { stdio: 'inherit',
    env: { ...process.env, PAPH_E2E_STORE: temporary ?? process.env.PAPH_E2E_STORE } });
  const interrupt = () => child.kill('SIGINT');
  process.once('SIGINT', interrupt);
  try {
    const [code] = await once(child, 'exit');
    process.exitCode = code ?? 1;
  } finally { process.off('SIGINT', interrupt); }
} finally {
  // Playwright's globalTeardown runs *before* webServer shutdown. The SQLite
  // owner must finish its lifespan and reap its worker before this tree goes away.
  if (temporary) await rm(temporary, { recursive: true });
}
