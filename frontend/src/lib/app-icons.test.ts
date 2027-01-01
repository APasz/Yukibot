import { existsSync, readdirSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { appIconSource, gameLabel } from './app-icons';

describe('app artwork', () => {
  it('covers every built-in app adapter, including apps outside the installer', () => {
    const root = new URL('../../../apps/', import.meta.url);
    const scopes = readdirSync(root, { withFileTypes: true })
      .filter((entry) => {
        if (!entry.isDirectory() || entry.name.startsWith('_')) return false;
        const module = new URL(`${entry.name}/__init__.py`, root);
        return existsSync(module);
      })
      .map((entry) => entry.name);
    expect(scopes.length).toBeGreaterThan(0);
    for (const scope of scopes) expect(appIconSource(scope), scope).not.toBeNull();
  });

  it('distinguishes Undead Legacy from vanilla 7 Days to Die', () => {
    const vanilla = appIconSource('sevendays');
    expect(appIconSource('sevendays', 'standard')).toBe(vanilla);
    expect(appIconSource('sevendays', 'undead_legacy')).toContain('undead_legacy.png');
    expect(appIconSource('sevendays', 'undead_legacy')).not.toBe(vanilla);
    expect(appIconSource('gmod', 'undead_legacy')).toBe(appIconSource('gmod'));
  });

  it('keeps the game icon and name for vanilla and undetected servers', () => {
    for (const loader of ['vanilla', null, undefined] as const) {
      expect(appIconSource('minecraft', 'standard', loader)).toBe(appIconSource('minecraft'));
      expect(gameLabel('Minecraft', 'minecraft', loader)).toBe('Minecraft');
    }
  });

  it.each([
    ['fabric', 'Fabric'],
    ['forge', 'Forge'],
    ['neoforge', 'NeoForge'],
    ['quilt', 'Quilt'],
    ['legacy_fabric', 'Legacy Fabric'],
  ] as const)('uses %s artwork and name only for Minecraft', (loader, name) => {
    expect(appIconSource('minecraft', 'standard', loader)).toContain(`/${loader}.png`);
    expect(gameLabel('Minecraft', 'minecraft', loader)).toBe(`Minecraft · ${name}`);
    expect(appIconSource('gmod', 'standard', loader)).toBe(appIconSource('gmod'));
    expect(gameLabel("Garry's Mod", 'gmod', loader)).toBe("Garry's Mod");
  });

  it.each(['custom_app', '', '__proto__', 'constructor', 'toString'])(
    'uses the generic icon for an unrecognised scope: %s',
    (scope) => expect(appIconSource(scope)).toBeNull(),
  );
});
