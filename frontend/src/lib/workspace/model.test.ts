import { describe, expect, it } from 'vitest';
import { workspaceArtwork, type ArtworkState } from './artwork';
import { visibleReadings } from './model';

describe('live activity', () => {
  const regular = { width: 90, urgent: false };
  const warning = { width: 130, urgent: true };

  it('uses the full row before reserving room for overflow', () => {
    expect(visibleReadings([regular, warning], 220, 45)).toEqual([true, true]);
    expect(visibleReadings([regular, warning], 219, 45)).toEqual([false, true]);
  });

  it('keeps warnings and then the first providers in their original positions', () => {
    expect(visibleReadings([regular, regular, warning], 265, 45)).toEqual([true, false, true]);
    expect(visibleReadings([{ width: 300, urgent: false }, regular, warning], 265, 45)).toEqual([
      false,
      true,
      true,
    ]);
    expect(visibleReadings([regular, warning], 100, 45)).toEqual([false, false]);
    expect(visibleReadings([], 100, 45)).toEqual([]);
  });
});

describe('workspace artwork', () => {
  const app = { scope: 'sevendays', install_profile: 'undead_legacy' } as const;
  const unknown = { running: null, player_count: null, activity: [] };

  it('uses the game banner across profiles and leaves other games on their instance gradient', () => {
    expect(workspaceArtwork(app, unknown, false)?.src).toContain('sevendays');
    expect(workspaceArtwork({ ...app, scope: 'other' }, unknown, false)).toBeNull();
  });

  it('lets a profile use live state without parsing any displayed labels', () => {
    const select = ({ nodeDown, clock, running, player_count }: ArtworkState) => {
      if (nodeDown || running === null) return null;
      if (!running) return { src: 'offline' };
      return { src: `${clock?.hour}-${player_count}` };
    };
    const catalog = new Map([
      ['sevendays/undead_legacy', select],
      ['sevendays', () => ({ src: 'default' })],
    ]);
    const running = {
      running: true,
      player_count: 0,
      activity: [
        { id: 'players', label: 'Players', value: '0 / 10', urgent: false },
        { id: 'time', label: 'Time', value: { day: 7, hour: 21 }, urgent: true },
      ],
    };
    expect(workspaceArtwork(app, unknown, false, catalog)).toBeNull();
    expect(workspaceArtwork(app, { ...unknown, running: false }, false, catalog)?.src).toBe(
      'offline',
    );
    expect(workspaceArtwork(app, running, false, catalog)?.src).toBe('21-0');
    expect(workspaceArtwork(app, running, true, catalog)).toBeNull();
  });
});
