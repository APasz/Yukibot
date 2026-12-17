import {
  ColorSpace,
  HSL,
  HSV,
  OKLCH,
  sRGB,
  contrastWCAG21,
  inGamut,
  parse,
  serialize,
  to,
  toGamut,
  type ColorTypes,
} from 'colorjs.io/fn';

for (const space of [sRGB, HSL, HSV, OKLCH]) ColorSpace.register(space);

export interface Rgba {
  readonly red: number;
  readonly green: number;
  readonly blue: number;
  readonly alpha: number;
}

export type ColorChannels = [number, number, number];
export type ColorFormat = 'hex' | 'rgb' | 'hsl' | 'oklch';
export type ColorChannelSpace = Exclude<ColorFormat, 'hex'> | 'hsv';
export type ColorResult =
  | { readonly ok: true; readonly color: Rgba; readonly gamutMapped: boolean }
  | { readonly ok: false; readonly error: string };

interface ChannelDefinition {
  readonly label: string;
  readonly unit: '' | '%' | '°';
  readonly min: number;
  readonly max?: number;
  readonly step: number;
  readonly scale: number;
}

interface ChannelSpaceDefinition {
  readonly space: ColorSpace;
  readonly channels: readonly [ChannelDefinition, ChannelDefinition, ChannelDefinition];
}

const hueChannel: ChannelDefinition = {
  label: 'Hue',
  unit: '°',
  min: 0,
  max: 360,
  step: 1,
  scale: 1,
};
const percentChannel = { unit: '%', min: 0, max: 100, step: 0.1, scale: 1 } as const;

export const COLOR_CHANNEL_SPACES: Readonly<Record<ColorChannelSpace, ChannelSpaceDefinition>> = {
  rgb: {
    space: sRGB,
    channels: [
      { label: 'Red', unit: '', min: 0, max: 255, step: 1, scale: 255 },
      { label: 'Green', unit: '', min: 0, max: 255, step: 1, scale: 255 },
      { label: 'Blue', unit: '', min: 0, max: 255, step: 1, scale: 255 },
    ],
  },
  hsl: {
    space: HSL,
    channels: [
      hueChannel,
      { label: 'Saturation', ...percentChannel },
      { label: 'Lightness', ...percentChannel },
    ],
  },
  hsv: {
    space: HSV,
    channels: [
      hueChannel,
      { label: 'Saturation', ...percentChannel },
      { label: 'Brightness', ...percentChannel },
    ],
  },
  oklch: {
    space: OKLCH,
    channels: [
      { label: 'Lightness', ...percentChannel, scale: 100 },
      { label: 'Chroma', unit: '', min: 0, step: 0.001, scale: 1 },
      hueChannel,
    ],
  },
};

export const COLOR_FORMATS: readonly ColorFormat[] = ['hex', 'rgb', 'hsl', 'oklch'];
export const MAX_COLOR_CODE_LENGTH = 256;
export const CONTRAST_REQUIREMENTS = [
  { label: 'Normal text · AA', minimum: 4.5 },
  { label: 'Normal text · AAA', minimum: 7 },
  { label: 'Large text · AA', minimum: 3 },
] as const;

function asLibraryColor(color: Rgba): ColorTypes {
  return { space: sRGB, coords: [color.red, color.green, color.blue], alpha: color.alpha };
}

function finiteNumber(value: number | null): number {
  if (value === null || !Number.isFinite(value))
    throw new TypeError('Expected a finite colour channel.');
  return value;
}

function convertColor(input: ColorTypes): ColorResult {
  const rgb = to(input, sRGB);
  const gamutMapped = !inGamut(rgb, sRGB, { epsilon: 0.000001 });
  if (gamutMapped && rgb.coords.every(Number.isFinite))
    toGamut(rgb, { method: 'css', space: sRGB });
  if (!rgb.coords.every(Number.isFinite))
    return { ok: false, error: 'These colour channels cannot be represented in sRGB.' };
  const [red, green, blue] = rgb.coords.map((channel) =>
    Math.max(0, Math.min(1, finiteNumber(channel))),
  ) as ColorChannels;
  return {
    ok: true,
    color: { red, green, blue, alpha: finiteNumber(rgb.alpha) },
    gamutMapped,
  };
}

/** Parse supported CSS colours without silently discarding transparency or missing channels. */
export function parseColor(value: string, allowAlpha = false): ColorResult {
  const text = value.trim();
  if (!text || text.length > MAX_COLOR_CODE_LENGTH)
    return { ok: false, error: 'Enter a HEX, RGB, HSL or OKLCH colour.' };
  let input: ReturnType<typeof parse>;
  try {
    input = parse(/^[\da-f]{3,8}$/i.test(text) ? `#${text}` : text);
  } catch {
    return { ok: false, error: 'Enter a valid HEX, RGB, HSL or OKLCH colour.' };
  }
  if (!input.coords.every((channel) => Number.isFinite(channel)) || !Number.isFinite(input.alpha))
    return { ok: false, error: 'Every colour channel must be a finite number.' };
  if (!allowAlpha && input.alpha !== 1)
    return { ok: false, error: 'This colour must be opaque. Remove the alpha value.' };
  return convertColor(input);
}

/** Validate trusted application values at the boundary, rather than substituting a colour. */
export function requireColor(value: string, allowAlpha = false): Rgba {
  const result = parseColor(value, allowAlpha);
  if (!result.ok) throw new TypeError(result.error);
  return result.color;
}

export function colorChannels(color: Rgba, mode: ColorChannelSpace, hue = 0): ColorChannels {
  const definition = COLOR_CHANNEL_SPACES[mode];
  const converted = to(asLibraryColor(color), definition.space);
  return converted.coords.map((value, index) => {
    const channel = definition.channels[index]!;
    if (value === null && channel.unit === '°') return hue;
    return Math.max(
      channel.min,
      Math.min(channel.max ?? Infinity, finiteNumber(value) * channel.scale),
    );
  }) as ColorChannels;
}

export function colorFromChannels(
  mode: ColorChannelSpace,
  channels: ColorChannels,
  alpha = 1,
): ColorResult {
  const definition = COLOR_CHANNEL_SPACES[mode];
  for (const [index, value] of channels.entries()) {
    const channel = definition.channels[index]!;
    if (
      !Number.isFinite(value) ||
      value < channel.min ||
      (channel.max !== undefined && value > channel.max)
    )
      return { ok: false, error: `${channel.label} is outside its valid range.` };
  }
  if (!Number.isFinite(alpha) || alpha < 0 || alpha > 1)
    return { ok: false, error: 'Opacity must be between 0 and 1.' };
  return convertColor({
    space: definition.space,
    coords: channels.map(
      (value, index) => value / definition.channels[index]!.scale,
    ) as ColorChannels,
    alpha,
  });
}

export function formatColor(color: Rgba, format: ColorFormat = 'hex'): string {
  const input = asLibraryColor(color);
  const output = format === 'hex' ? input : to(input, COLOR_CHANNEL_SPACES[format].space);
  const result = serialize(output, {
    format: format === 'hex' ? 'hex' : undefined,
    collapse: false,
    precision: 6,
  });
  return format === 'hex' ? result.toUpperCase() : result;
}

/** Composite in sRGB before measuring contrast; the comparison background must be opaque. */
export function colorContrast(foreground: Rgba, background: Rgba): number {
  if (background.alpha !== 1) throw new TypeError('The contrast background must be opaque.');
  const alpha = foreground.alpha;
  const composite: Rgba = {
    red: foreground.red * alpha + background.red * (1 - alpha),
    green: foreground.green * alpha + background.green * (1 - alpha),
    blue: foreground.blue * alpha + background.blue * (1 - alpha),
    alpha: 1,
  };
  return contrastWCAG21(asLibraryColor(composite), asLibraryColor(background));
}
