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

  it.each(['custom_app', '', '__proto__', 'constructor', 'toString'])(
    'uses the generic icon for an unrecognised scope: %s',
    (scope) => expect(appIconSource(scope)).toBeNull(),
  );
});
