import { fileURLToPath } from 'node:url';
import { configDefaults, defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { sentryVitePlugin } from '@sentry/vite-plugin';

// In dev, proxy the backend API routes to the FastAPI server. It listens on
// :8000 unless BACKEND_PORT says otherwise, which is how a second checkout runs
// alongside the first without either claiming the other's port.
const API_ROUTES = ['/me', '/agents', '/billing', '/projects', '/static', '/monitoring'];
const BACKEND = `http://localhost:${process.env.BACKEND_PORT ?? 8000}`;

export default defineConfig(({ mode }) => ({
  plugins: [
    react(),
    tailwindcss(),
    // With a token, it builds hidden source maps, uploads them with the commit as the release,
    // and deletes them from dist, which the backend serves file by file. Without one it is off.
    sentryVitePlugin({ disable: !process.env.SENTRY_AUTH_TOKEN }),
  ],
  // One .env at the repo root serves both sides; Vite exposes its VITE_* keys.
  envDir: '..',
  define: {
    'import.meta.env.RAILWAY_ENVIRONMENT_NAME': JSON.stringify(
      process.env.RAILWAY_ENVIRONMENT_NAME ?? 'local',
    ),
  },
  // The E2E suite (`vite --mode e2e`) runs without a Clerk instance; see e2e/clerk-stub.tsx.
  resolve:
    mode === 'e2e'
      ? {
          alias: {
            '@clerk/react': fileURLToPath(new URL('./e2e/clerk-stub.tsx', import.meta.url)),
          },
        }
      : {},
  build: { outDir: 'dist' },
  server: {
    proxy: Object.fromEntries(API_ROUTES.map((route) => [route, BACKEND])),
  },
  test: {
    environment: 'jsdom',
    // A concrete origin (not the opaque about:blank default) so localStorage
    // is available to tests that exercise the token store.
    environmentOptions: { jsdom: { url: 'http://localhost' } },
    // Node 25+ ships its own global localStorage, which shadows jsdom's and
    // warns on every access unless given a backing file. Tests want jsdom's.
    execArgv: ['--no-experimental-webstorage'],
    globals: true,
    setupFiles: './src/test/setup.ts',
    // Playwright's specs; `npm run e2e` runs them.
    exclude: [...configDefaults.exclude, 'e2e/**'],
  },
}));
