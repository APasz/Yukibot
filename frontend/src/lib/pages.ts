import { SIGN_IN_PATH } from './signin';
import { USER_SETTINGS_PATH } from './user-settings';

export const STATUS_DOCUMENT_ID = 'yukibot-status';
export const DEV_PREVIEWS_PATH = '/mod-web/dev/previews';
export const INLINE_PREVIEWS_PATH = '/mod-web/dev/inline-previews';
export const NOTIFICATION_PREVIEWS_PATH = '/mod-web/dev/notifications';
export type StandalonePageName =
  | 'monitor'
  | 'chat'
  | 'workspace'
  | 'artwork'
  | 'home'
  | 'about'
  | 'aliases'
  | 'users'
  | 'installer'
  | 'mirrors'
  | 'network'
  | 'signin'
  | 'settings';
export type PageName =
  | StandalonePageName
  | 'previews'
  | 'dev-previews'
  | 'status'
  | 'notification-preview'
  | 'chat-preview';

export function monitorNodeSegment(pathname: string) {
  return pathname.match(/^\/mod-web\/nodes\/([^/]+)\/system\/*$/)?.[1];
}

export function appSegments(pathname: string) {
  const match = pathname.match(/^\/mod-web\/nodes\/([^/]+)\/(mods|chat|artwork)\/([^/]+)\/*$/);
  if (!match?.[1] || !match[3]) return;
  return {
    page: match[2] === 'chat' || match[2] === 'artwork' ? match[2] : 'workspace',
    node_name: decodeURIComponent(match[1]),
    app_name: decodeURIComponent(match[3]),
  } as const;
}

export function resolvePage(pathname: string, search: string): PageName {
  const path = pathname.replace(/\/+$/, '');
  if (path === '' || path === '/mod-web') return 'home';
  if (monitorNodeSegment(path)) return 'monitor';
  const app = appSegments(path);
  if (app) return app.page;
  if (path === INLINE_PREVIEWS_PATH) return 'previews';
  if (path === NOTIFICATION_PREVIEWS_PATH) return 'notification-preview';
  if (path === '/mod-web/dev/chat') return 'chat-preview';
  if (path === DEV_PREVIEWS_PATH) return 'dev-previews';
  if (path.startsWith('/mod-web/dev/error/')) return 'status';
  if (path === SIGN_IN_PATH || path === '/auth/error') return 'signin';
  if (path === '/auth/about') return 'about';
  if (path === '/users' || path === '/mod-web/users') return 'users';
  if (path === '/profile' || path === '/mod-web/profile') return 'aliases';
  if (path === '/aliases' || path === '/mod-web/aliases') return 'aliases';
  if (path === '/app-installer' || path === '/mod-web/app-installer') return 'installer';
  if (path === '/mod-web/mirrors') return 'mirrors';
  if (path === USER_SETTINGS_PATH) return 'settings';
  if (path !== '/mod-web/frontend') return 'network';

  const preview = new URLSearchParams(search).get('page');
  if (preview === 'profile') return 'aliases';
  return preview === 'monitor' ||
    preview === 'users' ||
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
