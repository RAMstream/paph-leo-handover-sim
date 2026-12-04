import react from '@vitejs/plugin-react';
import { loadEnv } from 'vite';
import { defineConfig } from 'vitest/config';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'PAPH_');
  return {
    plugins: [react()],
    cacheDir: process.env.PAPH_VITE_CACHE,
    build: { license: { fileName: 'licenses/dependencies.md' } },
    server: {
      proxy: { '/api': { target: process.env.PAPH_API_ORIGIN || env.PAPH_API_ORIGIN || 'http://127.0.0.1:8000', changeOrigin: true } },
    },
    test: {
      environment: 'jsdom',
      include: ['src/**/*.test.{ts,tsx}'],
      restoreMocks: true,
    },
  };
});
