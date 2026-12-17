import { describe, expect, it } from 'vitest';
import {
  COLOR_FORMATS,
  colorChannels,
  colorContrast,
  colorFromChannels,
  formatColor,
  parseColor,
  requireColor,
  type ColorChannelSpace,
} from './color';

describe('colour parsing and formatting', () => {
  it.each([
    ['#abc', '#AABBCC'],
    ['  8b5cf6  ', '#8B5CF6'],
    ['rgb(139 92 246)', '#8B5CF6'],
    ['hsl(0 100% 50%)', '#FF0000'],
    ['oklch(62.7955% 0.257683 29.2339)', '#FF0000'],
    ['white', '#FFFFFF'],
  ])('normalizes %s to %s', (input, expected) => {
    expect(formatColor(requireColor(input))).toBe(expected);
  });

  it.each(['', '#ggg', '#12345', 'rgb(1 2)', 'oklch(none 0 0)', 'rgb(NaN 0 0)', 'var(--colour)'])(
    'rejects invalid or incomplete input: %s',
    (input) => {
      expect(parseColor(input).ok).toBe(false);
      expect(() => requireColor(input)).toThrow(TypeError);
    },
  );

  it('round trips every editable format without losing the stored colour', () => {
    const color = requireColor('#8B5CF6');
    for (const format of COLOR_FORMATS)
      expect(formatColor(requireColor(formatColor(color, format)))).toBe('#8B5CF6');
  });

  it('maps wide gamut input into sRGB and reports the adjustment', () => {
    const result = parseColor('oklch(70% 0.4 150)');
    expect(result.ok).toBe(true);
    if (!result.ok) throw new Error(result.error);
    expect(result.gamutMapped).toBe(true);
    for (const value of [result.color.red, result.color.green, result.color.blue]) {
      expect(value).toBeGreaterThanOrEqual(0);
      expect(value).toBeLessThanOrEqual(1);
    }
    const stored = parseColor(formatColor(result.color));
    expect(stored.ok && stored.gamutMapped).toBe(false);
  });

  it.each(['rgb(1e308 0 0)', 'oklch(50% 1e308 30)'])(
    'returns a validation error when conversion overflows: %s',
    (input) => {
      expect(parseColor(input)).toMatchObject({ ok: false });
      expect(() => requireColor(input)).toThrow(TypeError);
    },
  );

  it('preserves alpha across parsing, channel edits and every format when enabled', () => {
    const original = requireColor('#8B5CF680', true);
    expect(original.alpha).toBeCloseTo(128 / 255);
    for (const mode of ['rgb', 'hsl', 'hsv', 'oklch'] satisfies ColorChannelSpace[]) {
      const result = colorFromChannels(mode, colorChannels(original, mode), original.alpha);
      expect(result.ok && formatColor(result.color)).toBe('#8B5CF680');
    }
    for (const format of COLOR_FORMATS)
      expect(formatColor(requireColor(formatColor(original, format), true))).toBe('#8B5CF680');
    expect(formatColor(requireColor('transparent', true))).toBe('#00000000');
  });

  it.each(['#8B5CF680', '#0000', 'rgba(1, 2, 3, 0.5)', 'hsl(0 100% 50% / 80%)', 'transparent'])(
    'rejects alpha for opaque fields: %s',
    (input) => {
      expect(parseColor(input)).toMatchObject({
        ok: false,
        error: expect.stringContaining('opaque'),
      });
    },
  );

  it('accepts an explicitly opaque alpha value', () => {
    expect(formatColor(requireColor('#123456ff'))).toBe('#123456');
  });
});

describe('colour channels', () => {
  it.each(['rgb', 'hsl', 'hsv', 'oklch'] satisfies ColorChannelSpace[])(
    'round trips primary and achromatic colours through %s',
    (mode) => {
      for (const value of ['#FF0000', '#00FF00', '#0000FF', '#000000', '#FFFFFF', '#808080']) {
        const original = requireColor(value);
        const result = colorFromChannels(mode, colorChannels(original, mode, 240));
        expect(result.ok && formatColor(result.color)).toBe(value);
      }
    },
  );

  it('retains the chosen hue for achromatic colours', () => {
    expect(colorChannels(requireColor('#000000'), 'hsv', 270)).toEqual([270, 0, 0]);
    expect(colorChannels(requireColor('#FFFFFF'), 'hsv', 270)).toEqual([270, 0, 100]);
  });

  it('rejects invalid channels and alpha', () => {
    expect(colorFromChannels('rgb', [256, 0, 0]).ok).toBe(false);
    expect(colorFromChannels('hsl', [0, -1, 50]).ok).toBe(false);
    expect(colorFromChannels('oklch', [50, NaN, 0]).ok).toBe(false);
    expect(colorFromChannels('oklch', [50, 1e308, 30]).ok).toBe(false);
    expect(colorFromChannels('rgb', [0, 0, 0], -1).ok).toBe(false);
  });
});

describe('contrast', () => {
  it('measures known opaque pairs', () => {
    expect(colorContrast(requireColor('#000000'), requireColor('#FFFFFF'))).toBeCloseTo(21);
    expect(colorContrast(requireColor('#FFFFFF'), requireColor('#FFFFFF'))).toBeCloseTo(1);
    expect(colorContrast(requireColor('#777777'), requireColor('#FFFFFF'))).toBeCloseTo(4.478, 3);
  });

  it('composites translucent foregrounds before measuring', () => {
    const white = requireColor('#FFFFFF');
    expect(colorContrast(requireColor('rgb(0 0 0 / 50%)', true), white)).toBeCloseTo(3.97665, 4);
    expect(colorContrast(requireColor('transparent', true), white)).toBeCloseTo(1);
    expect(() => colorContrast(white, requireColor('#FFFFFF80', true))).toThrow('must be opaque');
  });
});
