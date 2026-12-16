import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// The standalone shell is built into the Python package, where
// `deepthought-graph view` serves it. `npm run dev` proxies the API to a
// running `deepthought-graph view` (port 8765 by default).
export default defineConfig({
  plugins: [react()],
  root: fileURLToPath(new URL('./src/shells/standalone', import.meta.url)),
  base: './',
  build: {
    outDir: fileURLToPath(new URL('../src/deepthought/apps/viewer/app', import.meta.url)),
    emptyOutDir: true,
  },
  server: {
    host: '127.0.0.1',
    proxy: { '/api': `http://127.0.0.1:${process.env.DEEPTHOUGHT_VIEW_PORT ?? 8765}` },
  },
  test: {
    root: fileURLToPath(new URL('.', import.meta.url)),
    include: ['src/**/*.test.ts'],
  },
});
