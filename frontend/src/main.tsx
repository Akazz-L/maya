import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import * as Sentry from '@sentry/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router-dom';
import { App } from './App';
import { ClerkWithRouter } from './auth/ClerkWithRouter';
import { initSentry } from './lib/sentry';
import './index.css';

const sentryDsn = import.meta.env.VITE_SENTRY_DSN as string | undefined;

// Unset in dev, tests and CI, so Sentry stays off and React keeps logging errors to the console.
if (sentryDsn) initSentry(sentryDsn);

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
