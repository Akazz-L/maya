// Sessions for the E2E suite: Clerk-shaped tokens, signed with a key pair made
// for this run. The backend checks them with Clerk's own verification, given
// the public half as CLERK_JWT_KEY, so a test signs in the way a writer does
// and a token signed with any other key is refused.
import {
  createPrivateKey,
  createPublicKey,
  generateKeyPairSync,
  randomUUID,
  sign,
} from 'node:crypto';
import type { Page } from '@playwright/test';

export const FRONTEND_URL = 'http://localhost:5180';
export const BACKEND_URL = 'http://127.0.0.1:8100';

export function rsaPrivateKey(): string {
  return generateKeyPairSync('rsa', {
    modulusLength: 2048,
    publicKeyEncoding: { type: 'spki', format: 'pem' },
    privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
  }).privateKey;
}

// Made once, where the config first loads (the runner), and inherited through
// the environment by every worker the runner starts.
process.env.E2E_SESSION_PRIVATE_KEY ??= rsaPrivateKey();
const SIGNING_KEY = createPrivateKey(process.env.E2E_SESSION_PRIVATE_KEY);

/** The PEM the backend verifies with (CLERK_JWT_KEY). */
export const SESSION_PUBLIC_KEY = createPublicKey(SIGNING_KEY)
  .export({ type: 'spki', format: 'pem' })
  .toString();

const base64url = (json: object) => Buffer.from(JSON.stringify(json)).toString('base64url');

/** A session token for a writer no other test has used. */
export function sessionToken({
  sub = `user_e2e_${randomUUID()}`,
  key = SIGNING_KEY,
}: { sub?: string; key?: Parameters<typeof sign>[2] } = {}): string {
  const now = Math.floor(Date.now() / 1000);
  const header = base64url({ alg: 'RS256', typ: 'JWT', kid: 'ins_e2e' });
  const claims = base64url({ sub, azp: FRONTEND_URL, iat: now, nbf: now, exp: now + 3600 });
  const signature = sign('sha256', Buffer.from(`${header}.${claims}`), key).toString('base64url');
  return `${header}.${claims}.${signature}`;
}

/** Sign in through the sign-in page, as the holder of `token`. */
export async function signIn(page: Page, token = sessionToken()): Promise<void> {
  await page.goto('/sign-in');
  await page.getByLabel('Session token').fill(token);
  await page.getByRole('button', { name: 'Sign in' }).click();
}
