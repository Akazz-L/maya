// The E2E suite's Clerk stand-in (e2e/clerk-stub.tsx) must never be what a
// writer's browser loads: only `vite --mode e2e` resolves @clerk/react to it,
// and it refuses to run with a live publishable key.
import { resolve } from 'node:path';
import { resolveConfig } from 'vite';

// Vitest runs from frontend/.
const STUB = resolve('e2e/clerk-stub.tsx');

async function resolveClerk(mode: string) {
  const config = await resolveConfig({ mode, logLevel: 'silent' }, 'build');
  return config.createResolver()('@clerk/react', resolve('src/main.tsx'));
}

describe('the E2E Clerk stub', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it('is not what a production build resolves @clerk/react to', async () => {
    const resolved = await resolveClerk('production');
    expect(resolved).toMatch(/node_modules\/@clerk\/react\//);
    expect(resolved).not.toBe(STUB);
  });

  it('is what the E2E mode resolves @clerk/react to', async () => {
    expect(await resolveClerk('e2e')).toBe(STUB);
  });

  it('refuses to load with a live publishable key', async () => {
    vi.stubEnv('VITE_CLERK_PUBLISHABLE_KEY', 'pk_live_x');
    await expect(import('../../e2e/clerk-stub')).rejects.toThrow('pk_test_');
  });

  it('loads with a test publishable key', async () => {
    vi.stubEnv('VITE_CLERK_PUBLISHABLE_KEY', 'pk_test_e2e');
    await expect(import('../../e2e/clerk-stub')).resolves.toHaveProperty('getToken');
  });
});
