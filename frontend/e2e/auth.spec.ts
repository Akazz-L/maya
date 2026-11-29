import { expect, test } from '@playwright/test';
import { BACKEND_URL, rsaPrivateKey, sessionToken, signIn } from './session';

test('a writer signs in, sees their empty shelf, and logs out', async ({ page }) => {
  await page.goto('/');
  await expect(page).toHaveURL(/\/sign-in$/);

  await signIn(page, sessionToken({ sub: 'user_e2e_ines' }));

  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole('heading', { name: 'Your projects' })).toBeVisible();
  // Only a session the backend accepted gets past the project list's 401 handling.
  await expect(page.getByText('No projects yet')).toBeVisible();

  await page.getByRole('button', { name: 'Account' }).click();
  await expect(page.getByText('user_e2e_ines@e2e.test')).toBeVisible();
  await page.getByRole('menuitem', { name: 'Log out' }).click();
  await expect(page).toHaveURL(/\/sign-in$/);
});

test('a token signed with any other key is refused, and the session ends', async ({ page }) => {
  const projects = page.waitForResponse((r) => new URL(r.url()).pathname === '/projects');
  await signIn(page, sessionToken({ key: rsaPrivateKey() }));

  expect((await projects).status()).toBe(401);
  await expect(page).toHaveURL(/\/sign-in$/);
  // An empty form is a fresh sign-in page, not the one the token was typed into.
  await expect(page.getByLabel('Session token')).toHaveValue('');
});

test("a writer cannot open another writer's project", async ({ page: owner, browser, request }) => {
  await signIn(owner, sessionToken());
  await owner.getByLabel('New project name').fill('The Salt Road');
  await owner.getByRole('button', { name: 'Create project' }).click();
  await expect(owner).toHaveURL(/\/p\/[0-9a-f-]+/);
  const projectId = /\/p\/([0-9a-f-]+)/.exec(owner.url())![1];

  const intruderContext = await browser.newContext();
  const intruder = await intruderContext.newPage();
  const intruderToken = sessionToken();
  await signIn(intruder, intruderToken);
  await expect(intruder.getByText('No projects yet')).toBeVisible();
  await intruder.goto(`/p/${projectId}`);
  // Someone else's project is a 404, and the workspace sends them home.
  await expect(intruder).toHaveURL(/\/$/);
  await expect(intruder.getByText('No projects yet')).toBeVisible();

  const asIntruder = { headers: { Authorization: `Bearer ${intruderToken}` } };
  expect((await request.get(`${BACKEND_URL}/projects/${projectId}`, asIntruder)).status()).toBe(
    404,
  );
  expect(
    (await request.get(`${BACKEND_URL}/projects/${projectId}/documents`, asIntruder)).status(),
  ).toBe(404);
  expect((await request.get(`${BACKEND_URL}/projects/${projectId}`)).status()).toBe(401);
  await intruderContext.close();
});
