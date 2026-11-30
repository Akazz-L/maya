// The app as a writer runs it (Vite, FastAPI and a migrated database) with two
// stand-ins: e2e/clerk-stub.tsx for Clerk's browser SDK, and e2e/fake-anthropic.ts
// for the Anthropic API. See docs/e2e.md.
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig, devices } from '@playwright/test';
import { BACKEND_URL, FRONTEND_URL, SESSION_PUBLIC_KEY } from './e2e/session';

const FAKE_ANTHROPIC_URL = 'http://127.0.0.1:8101';
// Recreated on every run, so each run starts from an empty, freshly migrated schema.
const DATABASE = join(tmpdir(), 'maya-e2e.db');

export default defineConfig({
  testDir: 'e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  // A flaky spec fails the run rather than passing on a second try.
  retries: 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: FRONTEND_URL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: [
    {
      name: 'anthropic',
      command: 'node e2e/fake-anthropic.ts',
      url: FAKE_ANTHROPIC_URL,
      env: { FAKE_ANTHROPIC_PORT: new URL(FAKE_ANTHROPIC_URL).port },
    },
    {
      name: 'backend',
      cwd: fileURLToPath(new URL('..', import.meta.url)),
      command: [
        `rm -f ${JSON.stringify(DATABASE)}`,
        'uv run alembic upgrade head',
        `uv run uvicorn backend.main:app --port ${new URL(BACKEND_URL).port}`,
      ].join(' && '),
      url: `${BACKEND_URL}/health`,
      // Every variable the backend reads is set here, so a developer's .env
      // (which load_dotenv never lets override these) cannot leak into a run.
      env: {
        DATABASE_URL: `sqlite+aiosqlite:///${DATABASE}`,
        CLERK_SECRET_KEY: 'sk_test_e2e',
        CLERK_JWT_KEY: SESSION_PUBLIC_KEY,
        CLERK_AUTHORIZED_PARTIES: FRONTEND_URL,
        ANTHROPIC_BASE_URL: FAKE_ANTHROPIC_URL,
        ANTHROPIC_API_KEY: 'e2e-fake-key',
        MONTHLY_BUDGET_USD: '5.00',
        SENTRY_DSN: '',
      },
    },
    {
      name: 'frontend',
      command: `npx vite --mode e2e --port ${new URL(FRONTEND_URL).port} --strictPort`,
      url: FRONTEND_URL,
      env: {
        BACKEND_PORT: new URL(BACKEND_URL).port,
        VITE_CLERK_PUBLISHABLE_KEY: 'pk_test_e2e',
        // Vite lets the process environment win over the repo's .env, so a developer's DSN stays out.
        VITE_SENTRY_DSN: '',
      },
    },
  ],
});
