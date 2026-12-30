// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import { frontendFailurePage } from './frontend-failure';
import { readFrontendFailurePreview } from './frontend-preview';

afterEach(() => {
  document.body.replaceChildren();
  window.history.replaceState(null, '', '/');
});

describe('frontend failure recovery', () => {
  it('retains the complete destination and presents technical details as plain text', () => {
    window.history.replaceState(null, '', '/mod-web/settings?tab=appearance#colours');
    const details = 'Error: <script>unexpected</script>';
    const page = frontendFailurePage(details);
    expect(page.title).toBe('Page could not load');
    expect(page.retry_url).toBe('/mod-web/settings?tab=appearance#colours');
    expect(page.detail_text).toBe(details);
    expect(page.actions).toEqual([{ label: 'Home', url: '/mod-web', new_tab: false }]);
  });

  it('does not enable failure previews through query parameters', () => {
    window.history.replaceState(null, '', '/auth/about?phase=render&frontend-preview=effect');
    expect(readFrontendFailurePreview()).toBeNull();
  });

  it('validates the development-only bootstrap using its generated contract', () => {
    const element = document.createElement('script');
    element.type = 'application/json';
    element.id = 'yukibot-frontend-preview';
    element.textContent = JSON.stringify({
      kind: 'frontend',
      label: 'Render',
      url: '/mod-web/dev/error/frontend-render',
      phase: 'render',
    });
    document.body.append(element);
    expect(readFrontendFailurePreview()?.phase).toBe('render');
    element.textContent = element.textContent.replace('"phase":"render"', '"phase":"invalid"');
    expect(() => readFrontendFailurePreview()).toThrow('invalid');
  });
});
