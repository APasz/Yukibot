import { describe, expect, it } from 'vitest';
import {
  checkedHomeSnapshot,
  checkedHomeUsage,
  capabilityGroups,
  homeOverview,
  pointTone,
  type HomeApp,
  type HomeCapability,
  type HomeNode,
} from './home';

const app: HomeApp = {
  name: 'test',
  title: 'Test',
  href: '/mod-web/nodes/yuki/mods/test',
  color: null,
  state: 'running',
  state_label: 'Running',
  install_profile: 'standard',
  players: [],
  capabilities: [],
  api_links: [],
};
const node: HomeNode = {
  name: 'test',
  label: 'Test',
  href: '/',
  availability: 'online',
  apps: [app],
  is_portal: false,
  high_latency: false,
};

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
    expect(() => checkedHomeSnapshot({ nodes: [{ ...node, degraded_since: 'bad' }] })).toThrow();
  });

  it('validates usage samples independently and within snapshots', () => {
    const usage = { test: { cpu_percent: 0, ram_percent: 100, storage_percent: null } };
    expect(checkedHomeUsage(usage)).toBe(usage);
    for (const cpu_percent of [-1, 101, '1', undefined]) {
      const bad = { test: { ...usage.test, cpu_percent } };
      expect(() => checkedHomeUsage(bad)).toThrow();
      expect(() => checkedHomeSnapshot({ nodes: [node], usage: bad })).toThrow();
    }
  });

  it.each(['players', 'api_links'])('requires the %s array used by cards', (field) => {
    const snapshot = { nodes: [node] };
    expect(checkedHomeSnapshot(snapshot)).toBe(snapshot);
    const incomplete = { ...app, [field]: undefined };
    expect(() => checkedHomeSnapshot({ nodes: [{ ...node, apps: [incomplete] }] })).toThrow();
  });

  it('partitions shortcuts solely by the featured flag and keeps server order', () => {
    const capabilities: HomeCapability[] = [
      { id: 'mods', label: 'Mods', href: '#mods', featured: false },
      { id: 'map', label: 'Map', href: '#map', featured: true },
      { id: 'configs', label: 'Configs', href: '#configs', featured: false },
      { id: 'chat', label: 'Chat', href: '#chat', featured: true },
    ];
    const { featured, secondary } = capabilityGroups(capabilities);
    expect(featured.map((item) => item.id)).toEqual(['map', 'chat']);
    expect(secondary.map((item) => item.id)).toEqual(['mods', 'configs']);
    expect(capabilities.map((item) => item.id)).toEqual(['mods', 'map', 'configs', 'chat']);
  });

  it('keeps healthy status in the tooltip and does not count the portal', () => {
    const online = {
      ...node,
      latency_ms: 2,
      discord_latency_ms: 93,
      system_uptime: '1h 2m',
      bot_uptime: '37m',
    };
    const view = homeOverview(
      { nodes: [online, { ...node, name: 'portal', is_portal: true }] },
      true,
    );
    expect(view).toMatchObject({
      total: 1,
      running: 1,
      alerts: 0,
      nodes: [
        {
          caption: '',
          icon: 'signal',
          running: [app],
          stale: false,
          label: 'Online',
          details: [
            { label: 'Portal to node', value: '2 ms' },
            { label: 'Discord', value: '93 ms' },
            { label: 'System uptime', value: '1h 2m' },
            { label: 'Bot uptime', value: '37m' },
          ],
        },
      ],
    });
  });

  it('omits durations for unknown last sightings and unknown degradation times', () => {
    const nodes: HomeNode[] = [
      { ...node, availability: 'offline' },
      { ...node, high_latency: true, updated_at: '2026-12-19T03:04:00Z' },
    ];
    const view = homeOverview({ nodes }, true);
    expect(view.nodes.map(({ caption }) => caption)).toEqual(['Offline', 'Degraded']);
    expect(view.nodes.map(({ details }) => details)).toEqual([[], []]);
    expect(view.refreshAt).toBe(Infinity);
  });

  it.each([
    [-10, '<1m'],
    [59, '<1m'],
    [60, '1m'],
    [3599, '59m'],
    [3600, '1h'],
    [3900, '1h 5m'],
    [86400, '1d'],
    [93700, '1d 2h'],
  ] as const)('formats an outage after %i seconds', (elapsed, duration) => {
    const updated_at = '2026-12-19T03:04:00Z';
    const nodes: HomeNode[] = [{ ...node, availability: 'offline', updated_at }];
    const view = homeOverview({ nodes }, true, Date.parse(updated_at) + elapsed * 1000);
    expect(view.nodes[0]?.caption).toBe(`Offline for ${duration}`);
  });

  it('keeps degraded readings live and distinguishes cached data from outages', () => {
    const updated_at = '2026-12-19T03:04:00Z';
    const degraded_since = '2026-12-19T01:02:30Z';
    const nodes: HomeNode[] = [
      { ...node, updated_at, degraded_since, high_latency: true, latency_ms: 650 },
      { ...node, name: 'other', availability: 'offline', updated_at },
    ];
    const view = homeOverview({ nodes }, true, Date.parse('2026-12-19T03:05:15Z'));
    expect(view).toMatchObject({
      alerts: 2,
      running: 1,
      refreshAt: Date.parse('2026-12-19T03:05:30Z'),
      nodes: [
        {
          status: 'degraded',
          stale: false,
          caption: 'Degraded for 2h 2m',
          details: [
            { label: 'Since', value: expect.any(String) },
            { label: 'Portal to node', value: '650 ms' },
          ],
        },
        {
          status: 'offline',
          stale: true,
          caption: 'Offline for 1m',
        },
      ],
    });
    const paused = homeOverview({ nodes }, false);
    expect(paused.running).toBe(0);
    expect(paused.refreshAt).toBe(Infinity);
    for (const cached of paused.nodes) {
      expect(cached).toMatchObject({
        status: 'cached',
        stale: true,
        details: [{ label: 'Last updated', value: expect.any(String) }],
      });
    }
  });
});
