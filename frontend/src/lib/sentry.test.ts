import * as Sentry from '@sentry/react';
import { beforeBreadcrumb, beforeSendSpan, initSentry, type StreamedSpan } from './sentry';

vi.mock('@sentry/react', () => ({ init: vi.fn(), browserTracingIntegration: vi.fn() }));

const TITLE = 'The Citadel Gate';

describe('what the frontend sends to Sentry', () => {
  it('sends its reports through the app, which ad blockers leave alone', () => {
    initSentry('https://publickey@o1.ingest.de.sentry.io/2');

    expect(Sentry.init).toHaveBeenCalledWith(expect.objectContaining({ tunnel: '/monitoring' }));
  });

  it('drops a click breadcrumb that names a chapter, and keeps a fetch breadcrumb', () => {
    const click = {
      category: 'ui.click',
      message: `nav > button[aria-label="Rename ${TITLE}"]`,
    };
    const fetch = { category: 'fetch', data: { method: 'GET', status_code: 200 } };

    expect(beforeBreadcrumb(click)).toBeNull();
    expect(beforeBreadcrumb(fetch)).toEqual(fetch);
  });

  it('drops the element names from web vital spans and keeps their timings', () => {
    const span = {
      name: 'LCP',
      attributes: {
        'browser.web_vital.lcp.element': `nav > button[title="${TITLE}"]`,
        'browser.web_vital.cls.source.1': `button[aria-label="${TITLE}"]`,
        'browser.web_vital.lcp.size': 4200,
      },
    } as unknown as StreamedSpan;

    expect(beforeSendSpan(span).attributes).toEqual({ 'browser.web_vital.lcp.size': 4200 });
  });
});
