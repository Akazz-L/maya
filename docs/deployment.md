# Deploying and keeping secrets

Notes to follow when Maya is first deployed.
The README mentions Railway as a possible host; the platform-specific steps below are the standard setup and have not been checked against a real deploy.

## Releases and versions

Maya follows semantic versioning and stays on `0.x` while it is in beta.
The `Release` workflow keeps one standing PR open against `develop`, titled `chore(develop): release X.Y.Z`.
It bumps the version in `pyproject.toml`, refreshes `uv.lock`, and writes `CHANGELOG.md` from the PR titles merged since the last release.
Merging that PR tags `vX.Y.Z` and publishes a GitHub release with the same notes.

| PR title | Version bump |
|---|---|
| `fix:`, `perf:` | patch |
| `feat:` | minor |
| `feat!:` or a `BREAKING CHANGE:` footer | minor, because the major stays at 0 |
| `docs:`, `chore:`, `ci:`, `test:`, `refactor:`, `style:`, `build:` | none, and hidden from the changelog |

To leave beta, merge a commit with a `Release-As: 1.0.0` footer.
Never edit `CHANGELOG.md`, the manifest, or the version by hand.

To see what is deployed, call `GET /health`.
It returns the `version` and the Railway `commit` of the running build.
Match the version to a tag, and the commit to `git log`.

Set the repository secret `RELEASE_PLEASE_TOKEN` to a fine-grained token with contents and pull-requests write.
Without it the workflow falls back to `GITHUB_TOKEN`, and the release PR does not run its required checks.
The repository setting "Allow GitHub Actions to create and approve pull requests" must also be on.

## Where configuration lives

The app reads all its settings from environment variables, so the same code runs everywhere and only the environment differs.

| Environment | Where the settings live |
|---|---|
| Local | `.env`, gitignored, with test values only. `.env.example` is committed with placeholders. |
| Production | The hosting platform's secret store, injected as environment variables at runtime. |

Do not create a `.env.production` file.
Production secrets should not sit in a file on a laptop or in the repository.

## Which values are secret

| Variable | Secret? | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | Yes | |
| `CLERK_SECRET_KEY` | Yes | Use the production Clerk instance's key. |
| `VITE_CLERK_PUBLISHABLE_KEY` | No | Public by design: it ships in the frontend bundle. |
| `CLERK_AUTHORIZED_PARTIES` | No | The public URL the app is served from. Required with a live Clerk key. |
| `STRIPE_SECRET_KEY` | Yes | See below. |
| `STRIPE_WEBHOOK_SECRET` | Yes | From the live webhook endpoint, not from the Stripe CLI. |
| `STRIPE_PRICE_STARTER`, `_PRO`, `_STUDIO` | No | The live-mode price ids. |
| `APP_URL` | No | The public HTTPS URL, used for checkout and portal return links. |
| `DATABASE_URL` | Yes | |
| `SENTRY_DSN` | No | The backend's Sentry project DSN, read at runtime. Unset, the backend sends nothing. |
| `VITE_SENTRY_DSN` | No | The frontend's Sentry project DSN, inlined at build time and read by the backend at runtime for the `/monitoring` tunnel. Unset, the SPA sends nothing. |
| `SENTRY_AUTH_TOKEN` | Yes | Build time. Uploads the SPA's source maps. Unset, nothing is uploaded. See Monitoring for the scope it must have. |
| `SENTRY_ORG`, `SENTRY_PROJECT` | No | Build time. The Sentry organization and the frontend project slug that the source maps go to. |

## Monitoring

Errors, traces and logs go to Sentry when the DSNs are set.
Without them, nothing is sent, and dev and the tests run without the Sentry SDK.

- The backend sends unhandled errors, failed chat and rewrite streams, a trace of every request, and its `logging` records at `INFO` and above.
  Each Anthropic call in a trace carries its model, token counts and latency.
- The frontend sends uncaught errors, React render errors, and a trace of each page load.
  Its API requests carry the trace headers, so a page load and the backend requests it made share one trace.
- The frontend sends to Sentry through the backend, because ad blockers block requests to Sentry's ingest host.
  The SPA posts its envelopes to `POST /monitoring` (`backend/routes/monitoring.py`), and the backend forwards them to Sentry unchanged.
  The path avoids the word "sentry", which blocklists match.
  The backend reads `VITE_SENTRY_DSN` at runtime for this, so the variable must reach the running service as well as the build, as Railway service variables do.
  The route takes no sign-in, like `/billing/webhook`, so errors on signed-out pages and after a session expires still arrive.
  Instead, it refuses anything but the SPA's own envelopes.
  It answers a 404 when `VITE_SENTRY_DSN` is unset, a 413 for a body over 1 MiB, a 400 for a body that is not a Sentry envelope, and a 403 for an envelope whose DSN differs from `VITE_SENTRY_DSN` in scheme, host, public key or project.
  It always forwards to the project of `VITE_SENTRY_DSN`, never to an address from the request, so it cannot relay to anywhere else.
  It returns Sentry's status and rate limit headers, or a 502 when Sentry cannot be reached.
  The backend does not trace these requests.
- Both sides report the Railway environment (`RAILWAY_ENVIRONMENT_NAME`) and use the commit (`RAILWAY_GIT_COMMIT_SHA`) as the release.
  The frontend gets its release only when `SENTRY_AUTH_TOKEN` is set, because the source map plugin injects it.
- With the token set, the build uploads hidden source maps and deletes them from `frontend/dist`, which the backend serves file by file.
- `SENTRY_AUTH_TOKEN` must be a Sentry organization auth token, which can only upload source maps and create releases.
  The Dockerfile takes it as a build ARG, and BuildKit records build ARGs in the build metadata of the stage that uses them, even though that stage is discarded.
  The narrow scope is what contains a leak, so never use a personal token with wider access.

A writer's manuscript is private, so these are never sent: request and response bodies, Anthropic prompts and completions, local variables in stack frames, SQL parameters, and user details such as the IP address.
The settings are in `backend/observability.py` and `frontend/src/lib/sentry.ts`.
The database engine sets `hide_parameters`, so a SQL error's message names its statement but not the values, such as a chapter body.
The frontend drops click and keypress breadcrumbs and turns INP spans off, because the SDK names an element by its `aria-label` and `title`, and the sidebar puts chapter titles there.
It also strips the LCP element and layout-shift source names from web vital spans, for the same reason.
`tests/test_observability.py` runs a chapter save, a rewrite, two failed streams and a failed database write with Sentry on, and fails if the chapter text or the model's rewrite appears in any envelope the backend sends.
It covers those paths only, and no test checks what the frontend sends beyond `frontend/src/lib/sentry.test.ts`, which checks the hooks above.
Exception messages are still sent, so never put prose into one.

Every request is traced.
Lower `traces_sample_rate` and `tracesSampleRate` when the span quota starts to matter.

## Stripe: going live

Test mode and live mode are separate worlds inside the same Stripe account.
Nothing created in test mode exists in live mode.

1. Complete the Stripe account activation: business details, identity verification and a payout bank account.
   Until then, live keys cannot take real payments.
2. In live mode, repeat the setup in [`billing.md`](billing.md#setting-up-stripe): one product and monthly price per plan, the customer portal settings, and the webhook endpoint.
3. The webhook endpoint is `https://<your domain>/billing/webhook`, for `customer.subscription.created`, `customer.subscription.updated` and `customer.subscription.deleted`.
   Nothing runs `stripe listen` in production: Stripe calls the endpoint directly, and the route is part of the FastAPI app.
4. Put the live values in the platform's secret store: the live key, the endpoint's `whsec_…`, the three live price ids and `APP_URL`.
5. Make sure the webhook route is reachable from outside, with nothing in front of the app blocking `/billing/webhook`.
6. Check the first payment with a real card on the cheapest plan, then refund it in the dashboard.

Common mistakes are reusing a test value in production, and using the CLI's `whsec_…` instead of the live endpoint's.
Either one makes checkout or every webhook fail.

## Handling the Stripe keys

- Prefer a restricted key (`rk_live_…`) over the full `sk_live_…`.
  Grant it only what the app uses: Checkout sessions, customers, billing portal sessions and subscriptions.
  If it leaks, the damage is limited.
- Never put live keys in a local `.env`, in chat, in logs or in CI output.
- Rotate a key if it is exposed.
  Stripe can roll a key with a grace period, after which the platform variable is updated.
- Use two-factor authentication and role-based access on the Stripe dashboard.
- Limit who can read the production variables on the platform.

## Separating environments

- Local, staging and production each get their own Stripe mode or account, Clerk instance and database.
- Staging can use Stripe test mode against a public URL.
  That is the one case where a test-mode webhook endpoint is registered in the dashboard.
- Never point a non-production environment at production data.

## Safeguards worth adding

These are not implemented yet.

- Refuse to start when `STRIPE_SECRET_KEY` is a live key but the webhook secret or the price ids are missing.
  `lifespan` in `backend/main.py` already does this for Clerk.
- Refuse to start when a `sk_live_` key is combined with test price ids, or the reverse.
  A mismatch fails every checkout.

## When to move to a secrets manager

For one app on one platform, the platform's variables are enough.
Move to a dedicated manager (AWS Secrets Manager, Doppler, 1Password) once there are several services, several teams, or compliance requirements.
