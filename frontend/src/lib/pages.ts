import { SIGN_IN_PATH } from './signin';
import { USER_SETTINGS_PATH } from './user-settings';

export const STATUS_DOCUMENT_ID = 'yukibot-status';
export const INLINE_PREVIEWS_PATH = '/mod-web/dev/inline-previews';
export const NOTIFICATION_PREVIEWS_PATH = '/mod-web/dev/notifications';
export type StandalonePageName =
  | 'monitor'
  | 'chat'
  | 'home'
  | 'about'
  | 'aliases'
  | 'installer'
  | 'mirrors'
  | 'network'
  | 'signin'
  | 'settings';
export type PageName =
  StandalonePageName | 'previews' | 'dev-previews' | 'status' | 'notification-preview';

export function monitorNodeSegment(pathname: string) {
  return pathname.match(/^\/mod-web\/nodes\/([^/]+)\/system\/*$/)?.[1];
}

export function chatSegments(pathname: string) {
  const match = pathname.match(/^\/mod-web\/nodes\/([^/]+)\/chat\/([^/]+)\/*$/);
  return match?.[1] && match[2] ? { node: match[1], app: match[2] } : undefined;
}

export function resolvePage(pathname: string, search: string): PageName {
  const path = pathname.replace(/\/+$/, '');
  if (path === '' || path === '/mod-web') return 'home';
  if (monitorNodeSegment(path)) return 'monitor';
  if (chatSegments(path)) return 'chat';
  if (path === INLINE_PREVIEWS_PATH) return 'previews';
  if (path === NOTIFICATION_PREVIEWS_PATH) return 'notification-preview';
  if (path === '/mod-web/dev/previews') return 'dev-previews';
  if (path.startsWith('/mod-web/dev/error/')) return 'status';
  if (path === SIGN_IN_PATH || path === '/auth/error') return 'signin';
  if (path === '/auth/about') return 'about';
  if (path === '/aliases' || path === '/mod-web/aliases') return 'aliases';
  if (path === '/app-installer' || path === '/mod-web/app-installer') return 'installer';
  if (path === '/mod-web/mirrors') return 'mirrors';
  if (path === USER_SETTINGS_PATH) return 'settings';
  if (path !== '/mod-web/frontend') return 'network';

  const preview = new URLSearchParams(search).get('page');
  return preview === 'monitor' ||
    preview === 'home' ||
    preview === 'about' ||
    preview === 'aliases' ||
    preview === 'installer' ||
    preview === 'mirrors' ||
    preview === 'settings' ||
    preview === 'signin'
    ? preview
    : 'network';
}
