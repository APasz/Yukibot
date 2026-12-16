import { SIGN_IN_PATH } from './signin';

export type PageName = 'about' | 'aliases' | 'installer' | 'mirrors' | 'network' | 'signin';

export function resolvePage(pathname: string, search: string): PageName {
  const path = pathname.replace(/\/+$/, '');
  if (path === SIGN_IN_PATH || path === '/auth/error') return 'signin';
  if (path === '/auth/about') return 'about';
  if (path === '/aliases' || path === '/mod-web/aliases') return 'aliases';
  if (path === '/app-installer' || path === '/mod-web/app-installer') return 'installer';
  if (path === '/mod-web/mirrors') return 'mirrors';
  if (path !== '/mod-web/frontend') return 'network';

  const preview = new URLSearchParams(search).get('page');
  return preview === 'about' ||
    preview === 'aliases' ||
    preview === 'installer' ||
    preview === 'mirrors' ||
    preview === 'signin'
    ? preview
    : 'network';
}
