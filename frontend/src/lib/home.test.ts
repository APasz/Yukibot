import { describe, expect, it } from 'vitest';
import { checkedHomeSnapshot, featuredCapabilities, pointTone, type HomeApp } from './home';

const app: HomeApp = {
  name: 'test',
  title: 'Test',
  href: '/mod-web/nodes/yuki/mods/test',
  color: null,
  state: 'running',
  state_label: 'Running',
  players: [],
  capabilities: [],
  api_links: [],
};
const node = { name: 'test', label: 'Test', href: '/', availability: 'online', apps: [app] };

describe('Home presentation contracts', () => {
  it('uses point availability, including overcommit, rather than utilisation', () => {
    expect(pointTone(-1, 20)).toBe('negative');
    expect(pointTone(0, 20)).toBe('negative');
    expect(pointTone(5, 20)).toBe('warning');
    expect(pointTone(6, 20)).toBe('neutral');
  });

  it('rejects malformed stream data before replacing the visible state', () => {
    expect(checkedHomeSnapshot({ nodes: [] })).toEqual({ nodes: [] });
    expect(() => checkedHomeSnapshot({ nodes: [{ availability: 'maybe' }] })).toThrow();
    expect(() => checkedHomeSnapshot({ nodes: [], unrecognised: true })).toThrow();
    expect(() => checkedHomeSnapshot({ nodes: [{ ...node, updated_at: 'invalid' }] })).toThrow();
  });

  it.each(['players', 'api_links'])('requires the %s array used by cards', (field) => {
    const snapshot = { nodes: [node] };
    expect(checkedHomeSnapshot(snapshot)).toBe(snapshot);
    const incomplete = { ...app, [field]: undefined };
    expect(() => checkedHomeSnapshot({ nodes: [{ ...node, apps: [incomplete] }] })).toThrow();
  });

  it('orders major features separately from the complete capability row', () => {
    const capabilities = [
      { id: 'map', label: 'Map', href: '#map', feature_order: 2 },
      { id: 'configs', label: 'Configs', href: '#configs', feature_order: null },
      { id: 'mods', label: 'Mods', href: '#mods', feature_order: 0 },
    ];
    expect(
      featuredCapabilities({ ...app, capabilities }).map((capability) => capability.id),
    ).toEqual(['mods', 'map']);
    expect(capabilities.map((capability) => capability.id)).toEqual(['map', 'configs', 'mods']);
  });
});
