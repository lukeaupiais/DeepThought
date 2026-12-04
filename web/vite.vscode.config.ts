import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The VS Code webview bundle: fixed file names, so the extension can point
// its panel at them, written into the extension's media folder.
export default defineConfig({
  plugins: [react()],
  root: fileURLToPath(new URL('./src/shells/vscode', import.meta.url)),
  base: './',
  build: {
    outDir: fileURLToPath(new URL('./vscode/media', import.meta.url)),
    emptyOutDir: true,
    rollupOptions: {
      output: {
        entryFileNames: 'main.js',
        chunkFileNames: '[name].js',
        assetFileNames: (asset) =>
          asset.names.some((name) => name.endsWith('.css')) ? 'main.css' : '[name][extname]',
      },
    },
  },
});
