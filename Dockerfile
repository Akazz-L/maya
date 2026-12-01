# syntax=docker/dockerfile:1

# Nixpacks could not build this repo reliably: it detects pyproject.toml at the
# root and runs the Python provider only, so adding the frontend build required
# a custom nixpacks.toml — which in turn dropped the provider's own build
# variables (NIXPACKS_UV_VERSION), breaking `pip install uv==`. A Dockerfile
# expresses both languages directly with no plan merging involved.

# --- Stage 1: build the SPA -------------------------------------------------
FROM node:22-slim AS frontend

WORKDIR /app/frontend

# Manifests first, so npm ci stays cached until dependencies actually change.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./

# Vite inlines VITE_* at build time, and Railway only forwards a service
# variable into the build when the Dockerfile declares it as an ARG. Without it
# the SPA throws on load and renders a blank page.
ARG VITE_CLERK_PUBLISHABLE_KEY
ENV VITE_CLERK_PUBLISHABLE_KEY=$VITE_CLERK_PUBLISHABLE_KEY
# Sentry, all optional. The DSN is inlined into the bundle. The two Railway
# variables name the environment and the release, since the image has no .git.
# The token, org and project upload the source maps. A build ARG is an
# environment variable to RUN, and this stage is discarded, so the token never
# reaches the runtime image.
ARG VITE_SENTRY_DSN
ARG RAILWAY_ENVIRONMENT_NAME
ARG RAILWAY_GIT_COMMIT_SHA
ARG SENTRY_AUTH_TOKEN
ARG SENTRY_ORG
ARG SENTRY_PROJECT
RUN npm run build

# --- Stage 2: runtime -------------------------------------------------------
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH

# Pinned to the version that generated uv.lock, so --frozen stays reproducible.
COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /usr/local/bin/uv

WORKDIR /app

# Dependency layer, isolated from application source so that editing backend
# code does not reinstall the whole dependency tree on every deploy.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY . .

# backend/main.py resolves the SPA at ../frontend/dist relative to itself, so
# the built assets have to land at exactly this path.
COPY --from=frontend /app/frontend/dist ./frontend/dist

EXPOSE 8000

# Railway injects $PORT; the fallback keeps `docker run` usable locally.
CMD ["sh", "-c", "alembic upgrade head && uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
