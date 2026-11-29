# End-to-end tests

The Playwright suite in `frontend/e2e/` drives the app the way a writer does: a real browser against Vite, the FastAPI backend and a freshly migrated SQLite database.
Two things are swapped out, so a run needs no secrets and makes no network call: Clerk's browser SDK, and the Anthropic API.

```bash
make e2e                                   # installs Chromium if needed, then runs the suite
cd frontend && npm run e2e -- --headed     # watch it
cd frontend && npm run e2e -- --debug -g "rewrite"   # step through one spec
cd frontend && npx playwright show-trace test-results/<test>/trace.zip
```

## What a run starts

`frontend/playwright.config.ts` starts three servers and stops them afterwards.
None is reused from an earlier run.

| Server | Port | What it is |
|---|---|---|
| `e2e/fake-anthropic.ts` | 8101 | A scripted Anthropic Messages API, streaming and not. |
| backend | 8100 | `alembic upgrade head` on a new SQLite file in the temp directory, then `uvicorn backend.main:app`. |
| frontend | 5180 | `vite --mode e2e`, proxying the API routes to port 8100. |

The backend's environment is set in full by the config, so a developer's `.env` cannot change a run: `load_dotenv` never overrides a variable that is already set.

## Signing in

The backend runs its production verification, `verify_session` in `backend/auth.py`, unchanged.
The suite makes an RSA key pair for each run and starts the backend with the public half as `CLERK_JWT_KEY`, the setting Clerk documents for verifying tokens without fetching its JWKS.
`e2e/session.ts` signs Clerk-shaped session tokens with the private half, so the backend accepts them for the same reasons it accepts Clerk's: signature, expiry and `azp` origin.
A token signed with any other key is refused, which one spec checks.

In the browser, `vite --mode e2e` resolves `@clerk/react` to `e2e/clerk-stub.tsx`.
Its sign-in page takes a session token instead of an email and password, and keeps it in `localStorage`.
It is not an auth bypass: it holds a token and nothing more, and a backend configured with Clerk's key refuses every token the suite signs.
Two guards keep it out of production, and `src/auth/e2eClerkStub.test.ts` tests both.

- Only the `e2e` mode resolves `@clerk/react` to the stub; a production build resolves the real package.
- The stub throws at load unless the publishable key starts with `pk_test_`.

## The model

`ANTHROPIC_BASE_URL` points the backend's Anthropic SDK at `e2e/fake-anthropic.ts`.
The backend code is unchanged, so the requests it builds and the event stream it parses are the production ones.
The fake picks its reply from the request, and a spec steers it through what it asks for.

| Request | Reply |
|---|---|
| Chat message `Draft: <prose>` | "Here is a first draft." and a `write_draft` proposal of `<prose>` |
| Any other chat message | "You said: <message>" |
| Selection rewrite | The selected passage, upper-cased |
| Anything else | One line of text |

Every reply streams in pieces of a few characters, so the SSE path is exercised as it is in production.
To test a new behavior, add a branch to `reply()` keyed on something the request contains.

## Reproducing a bug

Write the failing spec first, against the flow as a writer performs it, and run it with `-g`.
Each test signs in as a writer no other test has used, so specs run in parallel on one database.
Assert what the writer sees, or what the backend returns to `request`; reload the page to prove something was saved.

## In CI

`.github/workflows/e2e.yml` runs the suite on every pull request and on `main` and `develop`.
A failing run uploads `playwright-results`: a trace and a screenshot for each failed test, and the HTML report.
A flaky test fails the run; the config allows no retries.
