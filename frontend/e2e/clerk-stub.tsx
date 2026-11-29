// @clerk/react as the E2E suite runs it: no Clerk instance and no network.
// vite.config.ts swaps it in under `vite --mode e2e` only. It is not an auth
// bypass: the "session" is a token the suite signs, and the backend verifies it
// with the same code as a Clerk token (backend/auth.py), because the suite
// starts it with CLERK_JWT_KEY set to the suite's public key.
import { useState, useSyncExternalStore, type FormEvent, type ReactNode } from 'react';

if (!import.meta.env.VITE_CLERK_PUBLISHABLE_KEY?.startsWith('pk_test_')) {
  throw new Error('The E2E Clerk stub refuses to load without a pk_test_ publishable key.');
}

const STORAGE_KEY = 'maya.e2e.session';
const listeners = new Set<() => void>();

const readToken = () => localStorage.getItem(STORAGE_KEY);

function writeToken(token: string | null) {
  if (token) localStorage.setItem(STORAGE_KEY, token);
  else localStorage.removeItem(STORAGE_KEY);
  listeners.forEach((notify) => notify());
}

function subscribe(notify: () => void) {
  listeners.add(notify);
  return () => void listeners.delete(notify);
}

/** The token's subject, the Clerk user id. The backend checks the signature; this only reads. */
function subject(token: string): string {
  const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
  return (JSON.parse(atob(payload)) as { sub: string }).sub;
}

function useUserId(): string | null {
  const token = useSyncExternalStore(subscribe, readToken);
  return token ? subject(token) : null;
}

const signOut = async () => writeToken(null);

export const getToken = async () => readToken();

export function ClerkProvider({ children }: { children: ReactNode }) {
  return children;
}

export function useAuth() {
  const userId = useUserId();
  return { isLoaded: true, isSignedIn: userId !== null, userId, signOut };
}

export function useClerk() {
  return { signOut, openUserProfile: () => {} };
}

export function useUser() {
  const userId = useUserId();
  const user = userId ? { primaryEmailAddress: { emailAddress: `${userId}@e2e.test` } } : null;
  return { isLoaded: true, user };
}

/** Stands in for Clerk's form: takes a session token the suite minted. */
export function SignIn() {
  const [token, setToken] = useState('');
  const submit = (e: FormEvent) => {
    e.preventDefault();
    writeToken(token.trim());
  };
  return (
    <form onSubmit={submit} className="flex w-full max-w-sm flex-col gap-2">
      <label htmlFor="e2e-session-token">Session token</label>
      <textarea id="e2e-session-token" value={token} onChange={(e) => setToken(e.target.value)} />
      <button type="submit">Sign in</button>
    </form>
  );
}

export const SignUp = SignIn;
