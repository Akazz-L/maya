import { beforeBreadcrumb, beforeSendSpan, type StreamedSpan } from './sentry';

const TITLE = 'The Citadel Gate';

describe('what the frontend sends to Sentry', () => {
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
