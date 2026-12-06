import * as Sentry from '@sentry/react';
import type { Breadcrumb, BrowserOptions } from '@sentry/react';

/** A span as span streaming, the SDK's default, hands it to `beforeSendSpan`. */
export type StreamedSpan = Parameters<NonNullable<BrowserOptions['beforeSendSpan']>>[0];

// Sentry names a DOM element by its aria-label and title, and chapter titles live in both (DocumentSidebar).

/** Drops click and keypress breadcrumbs, whose message is the element's name. */
export function beforeBreadcrumb(breadcrumb: Breadcrumb): Breadcrumb | null {
  return breadcrumb.category?.startsWith('ui.') ? null : breadcrumb;
}

/** Drops the LCP element and layout-shift source names from web vital spans, and keeps their timings. */
export function beforeSendSpan(span: StreamedSpan): StreamedSpan {
  for (const key of Object.keys(span.attributes)) {
    if (/^browser\.web_vital\.(lcp\.element|cls\.source\.)/.test(key)) delete span.attributes[key];
  }
  return span;
}

export function initSentry(dsn: string): void {
  Sentry.init({
    dsn,
    // Ad blockers stop requests to Sentry's host, so envelopes go through the backend (backend/routes/monitoring.py).
    tunnel: '/monitoring',
    // Defined in vite.config.ts from Railway's variable, as the backend reads it.
    environment: import.meta.env.RAILWAY_ENVIRONMENT_NAME as string,
    // INP spans name the element the writer interacted with.
    integrations: [Sentry.browserTracingIntegration({ enableInp: false })],
    // shortcut: traces every page load, fine at today's traffic; lower it when the span quota binds.
    tracesSampleRate: 1.0,
    // Manuscripts are private: no request body or user detail leaves the browser for Sentry.
    dataCollection: { httpBodies: [], userInfo: false },
    beforeBreadcrumb,
    beforeSendSpan,
  });
}
