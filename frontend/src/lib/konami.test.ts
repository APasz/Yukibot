import { describe, expect, it } from 'vitest';
import { konamiCode } from './konami';

const arrows = [
  'ArrowUp',
  'ArrowUp',
  'ArrowDown',
  'ArrowDown',
  'ArrowLeft',
  'ArrowRight',
  'ArrowLeft',
  'ArrowRight',
];

describe('Homepage Konami code', () => {
  it('requires Enter and resets after every complete attempt', () => {
    const code = konamiCode();
    for (const [letters, expected] of [
      ['ab', 'denied'],
      ['Bz', 'denied'],
      ['xa', 'denied'],
      ['BA', 'unlocked'],
      ['bA', 'unlocked'],
      ['ba', 'unlocked'],
    ] as const) {
      for (const key of [...arrows, ...letters]) expect(code.press(key, 0)).toBeNull();
      expect(code.press('Enter', 0)).toBe(expected);
      expect(code.press('Enter', 0)).toBeNull();
    }
  });

  it('stays silent on incorrect arrows, missing or extra letters and non-letters', () => {
    const code = konamiCode();
    for (const keys of [
      [...arrows.slice(1), 'b', 'a'],
      [...arrows, 'ArrowDown', 'b', 'a'],
      [...arrows, 'b'],
      [...arrows, 'b', 'a', 'a'],
      [...arrows, 'b', '1'],
    ]) {
      for (const key of keys) code.press(key, 0);
      expect(code.press('Enter', 0)).toBeNull();
    }
  });

  it.each([
    [3_000, 'unlocked'],
    [3_001, null],
  ] as const)('handles overlapping starts and a %i ms gap before Enter', (gap, expected) => {
    const code = konamiCode();
    let now = 0;
    for (const key of ['ArrowUp', ...arrows, 'b', 'a']) {
      now += 3_000;
      code.press(key, now);
    }
    expect(code.press('Enter', now + gap)).toBe(expected);
  });
});
