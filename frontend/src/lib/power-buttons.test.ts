import { describe, expect, it } from 'vitest';
import { defaultPowerButtons, powerButtonStyles } from '../generated/power-buttons';
import { powerIcon, powerTone } from './power-buttons';

describe('power controls', () => {
  it('reserves the play icon for an actual start action', () => {
    expect(powerIcon('start', 'playback')).toBe('play');
    expect(powerIcon('start', 'classic')).toBe('power');
    for (const style of powerButtonStyles) {
      expect(powerIcon(null, style)).toBe('power');
      expect(powerIcon('stop', style)).toBe('stop');
      expect(powerIcon('kill', style)).toBe('disabled');
    }
  });

  it('applies the error colour override only to Home Stop', () => {
    const settings = { ...defaultPowerButtons, home_stop_error: true };
    expect(powerTone('stop', 'home_start_stop', defaultPowerButtons)).toBe('warning');
    expect(powerTone('stop', 'home_start_stop', settings)).toBe('negative');
    expect(powerTone('start', 'home_start_stop', settings)).toBe('positive');
    expect(powerTone('stop', 'app_start_stop', settings)).toBe('warning');
    expect(powerTone('kill', 'app_kill', settings)).toBe('negative');
  });
});
