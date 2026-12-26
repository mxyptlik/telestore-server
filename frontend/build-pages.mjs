import { mkdir, copyFile, writeFile } from 'node:fs/promises';
import { build } from 'vite';

// Only the public routes are bundled. Never boot the session or dashboard on Pages.
await build({
  mode: 'pages',
  base: '/telestore-server/',
  build: { outDir: 'dist-pages' },
  plugins: [{
    name: 'public-entry',
    transformIndexHtml: {
      order: 'pre',
      handler(html) {
        if (!html.includes('/src/main.tsx')) throw new Error('Missing application entry');
        return html.replace('/src/main.tsx', '/src/pages-entry.tsx');
      },
    },
  }],
});
for (const route of ['landing', 'developers', 'docs', 'docs/client-library']) {
  await mkdir(`dist-pages/${route}`, { recursive: true });
  await copyFile('dist-pages/index.html', `dist-pages/${route}/index.html`);
}
await writeFile('dist-pages/.nojekyll', '');
