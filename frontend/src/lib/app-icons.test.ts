import { existsSync, readdirSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { appIconSource } from './app-icons';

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

  it('uses the game icon for Vanilla and each loader’s own artwork for modded servers', () => {
    expect(appIconSource('minecraft', 'standard', 'vanilla')).toBe(appIconSource('minecraft'));
    for (const loader of ['fabric', 'forge', 'neoforge'] as const) {
      expect(appIconSource('minecraft', 'standard', loader)).toContain(`/${loader}.png`);
      expect(appIconSource('gmod', 'standard', loader)).toBe(appIconSource('gmod'));
    }
  });

  it.each(['custom_app', '', '__proto__', 'constructor', 'toString'])(
    'uses the generic icon for an unrecognised scope: %s',
    (scope) => expect(appIconSource(scope)).toBeNull(),
  );
});
