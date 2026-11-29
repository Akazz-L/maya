import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { RequireAuth } from './RequireAuth';
import { listProjects } from '../api/endpoints';
import { clerk } from '../test/clerk';

function renderProtected() {
  return render(
    <MemoryRouter>
      <Routes>
        <Route element={<RequireAuth />}>
          <Route path="/" element={<p>Projects</p>} />
        </Route>
        <Route path="/sign-in" element={<p>Sign in</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

function refuseTheSession() {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(
    new Response('{"detail":"Invalid or expired session"}', { status: 401 }),
  );
}

afterEach(() => vi.restoreAllMocks());

describe('RequireAuth', () => {
  it('shows the protected screen to a signed-in writer', () => {
    renderProtected();
    expect(screen.getByText('Projects')).toBeInTheDocument();
  });

  it('sends a signed-out visitor to sign in', () => {
    clerk.isSignedIn = false;
    renderProtected();
    expect(screen.getByText('Sign in')).toBeInTheDocument();
    expect(screen.queryByText('Projects')).not.toBeInTheDocument();
  });

  it('signs the writer out when the backend refuses a session Clerk still holds', async () => {
    renderProtected();
    refuseTheSession();

    await expect(listProjects()).rejects.toThrow(/sign in again/);
    expect(clerk.signOut).toHaveBeenCalledOnce();
  });

  it('stops signing out once the protected screens are gone', async () => {
    renderProtected().unmount();
    refuseTheSession();

    await expect(listProjects()).rejects.toThrow(/sign in again/);
    expect(clerk.signOut).not.toHaveBeenCalled();
  });
});
