export type PageName = 'about' | 'aliases' | 'network';

export function resolvePage(pathname: string, search: string): PageName {
  const path = pathname.replace(/\/+$/, '');
  if (path === '/auth/about') return 'about';
  if (path === '/aliases' || path === '/mod-web/aliases') return 'aliases';
  if (path !== '/mod-web/frontend') return 'network';

  const preview = new URLSearchParams(search).get('page');
  return preview === 'about' || preview === 'aliases' ? preview : 'network';
}
