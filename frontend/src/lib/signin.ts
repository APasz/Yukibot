export const SIGN_IN_PATH = '/auth/signin';

export function signInHref(nextPath: string, remember = false): string {
  const query = new URLSearchParams({ next_path: nextPath });
  if (remember) query.set('remember', 'true');
  return `${SIGN_IN_PATH}?${query}`;
}

export function redirectToSignIn(): void {
  const { pathname, search, hash } = window.location;
  window.location.replace(signInHref(pathname + search + hash));
}
