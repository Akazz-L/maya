import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import * as Sentry from '@sentry/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router-dom';
import { App } from './App';
import { ClerkWithRouter } from './auth/ClerkWithRouter';
import './index.css';

const sentryDsn = import.meta.env.VITE_SENTRY_DSN as string | undefined;

// Unset in dev, tests and CI, so Sentry stays off and React keeps logging errors to the console.
if (sentryDsn) {
  Sentry.init({
    dsn: sentryDsn,
    // Defined in vite.config.ts from Railway's variable, as the backend reads it.
    environment: import.meta.env.RAILWAY_ENVIRONMENT_NAME as string,
    integrations: [Sentry.browserTracingIntegration()],
    // shortcut: traces every page load, fine at today's traffic; lower it when the span quota binds.
    tracesSampleRate: 1.0,
    // Manuscripts are private: no request body or user detail leaves the browser for Sentry.
    dataCollection: { httpBodies: [], userInfo: false },
  });
}

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false, retry: false } },
});

const reportRenderErrors = sentryDsn
  ? {
      onUncaughtError: Sentry.reactErrorHandler(),
      onCaughtError: Sentry.reactErrorHandler(),
      onRecoverableError: Sentry.reactErrorHandler(),
    }
  : {};

createRoot(document.getElementById('root')!, reportRenderErrors).render(
  <StrictMode>
    <BrowserRouter>
      <ClerkWithRouter>
        <QueryClientProvider client={queryClient}>
          <App />
        </QueryClientProvider>
      </ClerkWithRouter>
    </BrowserRouter>
  </StrictMode>,
);
