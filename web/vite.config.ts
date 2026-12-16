import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// The standalone shell is built into the Python package, where
// `deepthought-graph view` serves it. `npm run dev` proxies the API to a
// running `deepthought-graph view` (port 8765 by default).
// `vite build --mode embedded` builds the embedded shell into its `embedded/`
// folder, served at /embedded/index.html.
const app = fileURLToPath(new URL('../src/deepthought/apps/viewer/app', import.meta.url));

export default defineConfig(({ mode }) => {
  const embedded = mode === 'embedded';
  return {
    plugins: [react()],
    root: fileURLToPath(new URL(`./src/shells/${embedded ? 'embedded' : 'standalone'}`, import.meta.url)),
    base: './',
    build: {
      outDir: embedded ? `${app}/embedded` : app,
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
  };
});
