import { afterEach, expect, it, vi } from 'vitest';
import { redirectToSignIn } from './signin';

afterEach(() => vi.unstubAllGlobals());

it('replaces the expired page with sign-in and retains query parameters and fragments', () => {
  const replace = vi.fn();
  vi.stubGlobal('window', {
    location: {
      pathname: '/mod-web/app-installer',
      search: '?node=yuki&job=42',
      hash: '#output',
      replace,
    },
  });
  redirectToSignIn();
  const url = new URL(replace.mock.calls[0]![0] as string, 'https://example.invalid');
  expect(url.pathname).toBe('/auth/signin');
  expect(url.searchParams.get('next_path')).toBe('/mod-web/app-installer?node=yuki&job=42#output');
});
