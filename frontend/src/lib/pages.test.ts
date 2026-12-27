import { describe, expect, it } from 'vitest';
import { resolvePage } from './pages';

describe('standalone page routing', () => {
  it.each([
    ['/', '', 'home'],
    ['/mod-web/nodes/alpha%20node/chat/my%20game/', '?embedded=1', 'chat'],
    ['/mod-web/nodes/alpha%20node/mods/my%20game/', '?tab=console', 'workspace'],
    ['/mod-web/nodes/alpha%20node/artwork/my%20game/', '', 'artwork'],
    ['/mod-web/nodes/alpha/mods/game/extra', '', 'network'],
    ['/mod-web/nodes/alpha/chat/', '', 'network'],
    ['/mod-web/nodes/alpha/chat/game/extra', '', 'network'],
    ['/mod-web/nodes/portal/system', '?tab=logs', 'monitor'],
    ['/mod-web/nodes/alpha%20node/system/', '?tab=operations&operation_id=123', 'monitor'],
    ['/mod-web/frontend/', '?page=monitor&node=erin', 'monitor'],
    ['/mod-web', '?dev_api=1', 'home'],
    ['/mod-web/', '', 'home'],
    ['/mod-web/frontend/', '?page=home', 'home'],
    ['/mod-web/dev/previews', '', 'dev-previews'],
    ['/mod-web/dev/notifications', '', 'notification-preview'],
    ['/mod-web/dev/chat', '', 'chat-preview'],
    ['/mod-web/dev/inline-previews', '?scenario=aliases-conflict', 'previews'],
    ['/mod-web/dev/error/access-denied', '', 'status'],
    ['/mod-web/frontend/', '?page=previews', 'network'],
    ['/auth/signin', '', 'signin'],
    ['/auth/signin/', '?page=aliases', 'signin'],
    ['/auth/error', '?detail=Cancelled', 'signin'],
    ['/mod-web/frontend/', '?page=signin', 'signin'],
    ['/auth/about', '?page=aliases', 'about'],
    ['/auth/about/', '', 'about'],
    ['/aliases', '?page=about', 'aliases'],
    ['/mod-web/aliases', '?page=about', 'aliases'],
    ['/mod-web/aliases/', '', 'aliases'],
    ['/app-installer', '?page=about', 'installer'],
    ['/mod-web/app-installer/', '', 'installer'],
    ['/mod-web/mirrors/', '?page=about', 'mirrors'],
    ['/mod-web/settings/', '?next_path=%2Fmod-web', 'settings'],
    ['/mod-web/frontend/', '?page=settings', 'settings'],
    ['/mod-web/frontend/', '?page=mirrors', 'mirrors'],
    ['/mod-web/network', '?page=about', 'network'],
    ['/mod-web/frontend/', '?page=about', 'about'],
    ['/mod-web/frontend', '?page=aliases', 'aliases'],
    ['/mod-web/frontend/', '?page=installer', 'installer'],
    ['/mod-web/frontend/', '?page=unknown', 'network'],
    ['/mod-web/frontend/', '', 'network'],
  ])('resolves %s%s to %s', (path, query, expected) => {
    expect(resolvePage(path, query)).toBe(expected);
  });
});
