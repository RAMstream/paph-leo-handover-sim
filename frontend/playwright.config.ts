import { defineConfig } from '@playwright/test';
import { fileURLToPath } from 'node:url';

const project = fileURLToPath(new URL('../', import.meta.url));
const external = process.env.PAPH_E2E_LIVE_URL;
if (!process.env.PAPH_E2E_STORE) throw new Error('Use npm run test:e2e --workspace frontend (or provide a test store)');
export default defineConfig({
  testDir: './e2e', testMatch: '*.spec.ts', workers: 1, timeout: 90_000, retries: 0,
  expect: { timeout: 12_000 },
  use: { baseURL: external ?? 'http://127.0.0.1:5189', browserName: 'chromium', screenshot: 'only-on-failure', trace: 'retain-on-failure' },
  webServer: external ? undefined : [
    { command: 'uv run --frozen --offline paph serve --port 8109 --store-root "$PAPH_E2E_STORE" --dataset-root "$PAPH_E2E_STORE/orbits" --calibration src/paph/resources/fixtures/calibration --allow-origin http://127.0.0.1:5189', cwd: project,
      url: 'http://127.0.0.1:8109/api/v1/health', reuseExistingServer: false,
      env: { OMP_NUM_THREADS: '1', MKL_NUM_THREADS: '1', OPENBLAS_NUM_THREADS: '1' }, gracefulShutdown: {signal: 'SIGTERM', timeout: 6500} },
    { command: 'npm run dev --workspace frontend -- --host 127.0.0.1 --port 5189 --strictPort', cwd: project,
      url: 'http://127.0.0.1:5189', env: { PAPH_API_ORIGIN: 'http://127.0.0.1:8109',
        PAPH_VITE_CACHE: `${process.env.PAPH_E2E_STORE}/vite-cache` }, reuseExistingServer: false },
  ],
});
