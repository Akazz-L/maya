// The writing loop against the running app. The model is e2e/fake-anthropic.ts:
// "Draft: <prose>" in the chat proposes <prose>, and a rewrite upper-cases the
// selected passage.
import { expect, test, type Page } from '@playwright/test';
import { signIn } from './session';

async function createProject(page: Page, name: string) {
  await signIn(page);
  await page.getByLabel('New project name').fill(name);
  await page.getByRole('button', { name: 'Create project' }).click();
  await expect(page.getByRole('textbox', { name: 'Document title' })).toHaveValue('Story Bible');
}

async function newChapter(page: Page) {
  await page.getByRole('button', { name: 'New chapter' }).click();
  await expect(page.getByRole('textbox', { name: 'Document title' })).toHaveValue('Untitled');
}

const body = (page: Page) => page.getByRole('textbox', { name: 'Document body' });

/** Resolves once an autosave carrying `text` has reached the backend. */
const savedWith = (page: Page, text: string) =>
  page.waitForResponse(
    (r) => r.request().method() === 'PATCH' && !!r.request().postData()?.includes(text),
  );

test('a new project is listed on the shelf and opens on its story bible', async ({ page }) => {
  await createProject(page, 'The Salt Road');
  await expect(page.getByRole('banner')).toContainText('The Salt Road');

  await page.goto('/');
  await page.getByRole('link', { name: /The Salt Road/ }).click();
  await expect(page.getByRole('textbox', { name: 'Document title' })).toHaveValue('Story Bible');
});

test('a chapter written by hand is saved and survives a reload', async ({ page }) => {
  await createProject(page, 'Hand-written');
  await newChapter(page);

  const saved = savedWith(page, 'Ines had walked it twice.');
  await page.getByRole('textbox', { name: 'Document title' }).fill('Harrow');
  await body(page).click();
  await page.keyboard.type('Ines had walked it twice.');
  await saved;
  await expect(page.getByText('Saved')).toBeVisible();

  await page.reload();
  await expect(page.getByRole('textbox', { name: 'Document title' })).toHaveValue('Harrow');
  await expect(body(page)).toHaveText('Ines had walked it twice.');
  await expect(page.getByRole('navigation', { name: 'Documents' })).toContainText('Harrow');
});

test('the chat streams a reply, and an accepted draft becomes the chapter', async ({ page }) => {
  await createProject(page, 'Chatted');
  await newChapter(page);
  const conversation = page.getByRole('log', { name: 'Conversation' });

  const stream = page.waitForResponse((r) => r.url().endsWith('/chat/stream'));
  await page.getByRole('textbox', { name: 'Message' }).fill('What should happen first?');
  await page.getByRole('button', { name: 'Send' }).click();
  await expect(conversation).toContainText('You said: What should happen first?');
  // The reply reached the browser as several deltas, not as one finished message.
  const frames = (await (await stream).text()).split('\n\n').filter(Boolean);
  const deltas = frames
    .map((f) => JSON.parse(f.slice('data: '.length)))
    .filter((e) => e.type === 'delta');
  expect(deltas.length).toBeGreaterThan(1);
  expect(deltas.map((e) => e.text).join('')).toBe('You said: What should happen first?');

  await page
    .getByRole('textbox', { name: 'Message' })
    .fill('Draft: The salt road ran west for three days.');
  await page.getByRole('button', { name: 'Send' }).click();
  await expect(conversation).toContainText('Here is a first draft.');
  const review = page.getByRole('toolbar', { name: 'Review proposal' });
  const saved = savedWith(page, 'The salt road ran west for three days.');
  await review.getByRole('button', { name: 'Accept' }).click();

  await expect(review).toBeHidden();
  await expect(body(page)).toHaveText('The salt road ran west for three days.');
  await saved;
  await page.reload();
  await expect(body(page)).toHaveText('The salt road ran west for three days.');
});

for (const { choice, expected } of [
  { choice: 'Accept', expected: 'The road ran west for three DAYS.' },
  { choice: 'Discard', expected: 'The road ran west for three days.' },
] as const) {
  test(`a selection rewrite is applied only on ${choice}`, async ({ page }) => {
    await createProject(page, `Rewritten ${choice}`);
    await newChapter(page);
    const typed = savedWith(page, 'The road ran west for three days.');
    await body(page).click();
    await page.keyboard.type('The road ran west for three days.');
    await typed;

    // Select "days." from the end of the line.
    for (let i = 0; i < 'days.'.length; i++) await page.keyboard.press('Shift+ArrowLeft');
    await page.getByRole('button', { name: /Rewrite/ }).click();
    await page.getByRole('textbox', { name: 'Rewrite instruction' }).fill('Shout it.');
    await page
      .getByRole('dialog', { name: 'Rewrite selection' })
      .getByRole('button', { name: 'Rewrite' })
      .click();

    const review = page.getByRole('toolbar', { name: 'Review rewrite' });
    const saved = choice === 'Accept' ? savedWith(page, expected) : null;
    await review.getByRole('button', { name: choice }).click();
    await expect(review).toBeHidden();
    await expect(body(page)).toHaveText(expected);

    await saved;
    await page.reload();
    await expect(body(page)).toHaveText(expected);
  });
}
