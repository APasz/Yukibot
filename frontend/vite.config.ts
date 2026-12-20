import { defineConfig, transformWithEsbuild, type Plugin } from 'vite';
import { svelte } from '@sveltejs/vite-plugin-svelte';
import { resolve } from 'node:path';
import { readFile } from 'node:fs/promises';

const backend = process.env.YUKIBOT_BACKEND_URL ?? 'http://127.0.0.1:3180';

function startupRecovery(): Plugin {
  return {
    name: 'startup-recovery',
    transformIndexHtml: {
      order: 'post',
      async handler(html) {
        const [fallback, source] = await Promise.all([
          readFile(resolve(import.meta.dirname, 'src/generated/frontend-fallback.html'), 'utf8'),
          readFile(resolve(import.meta.dirname, 'src/boot.ts'), 'utf8'),
        ]);
        const { code } = await transformWithEsbuild(source, 'boot.ts', {
          loader: 'ts',
          target: 'es2022',
          minify: true,
        });
        const root = '<div id="app"></div>';
        if (html.split(root).length !== 2)
          throw new Error('The frontend application root is missing or duplicated.');
        return html.replace(
          root,
          `${fallback}${root}<script>${code.replaceAll('</script', '<\\/script')}</script>`,
        );
      },
    },
  };
}

export default defineConfig({
  plugins: [svelte(), startupRecovery()],
  base: '/mod-web/frontend/',
  server: {
    proxy: {
      '/api': backend,
      '/auth': backend,
      '^/mod-web(?!/frontend(?:/|$))': backend,
    },
  },
  build: {
    target: 'es2022',
    manifest: true,
    rollupOptions: {
      preserveEntrySignatures: 'exports-only',
      input: {
        index: resolve(import.meta.dirname, 'index.html'),
        map: resolve(import.meta.dirname, 'src/map/client.ts'),
        workspace: resolve(import.meta.dirname, 'src/workspace.ts'),
        'embedded-chat': resolve(import.meta.dirname, 'src/embedded-chat.ts'),
      },
      output: {
        entryFileNames: (chunk) => (chunk.name === 'map' ? 'map.js' : 'assets/[name]-[hash].js'),
      },
    },
  },
});
