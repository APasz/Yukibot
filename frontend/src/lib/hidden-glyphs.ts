import type { HiddenValueStyle } from './user-settings';

export const hiddenValueStyles = {
  single_stroke: 'Single Stroke',
  spliced_type: 'Spliced Type',
  segments: 'Segments',
} satisfies Record<HiddenValueStyle, string>;

// Each position keeps its own family so a sweep changes the shape as little as possible.
export const glyphs = [
  { stroke: 'FE', splice: 'RKDX', base: 'M-3 4V-4H2M-3 0H3V4', extra: 'M0 -4V0' },
  { stroke: '68', splice: '6583', base: 'M-3 -4H3V0H-2V4', extra: 'M1 0V4' },
  { stroke: 'PR', splice: 'NWYZ', base: 'M-3 -4V0H3V-4M0 0V4', extra: 'M-3 4H0' },
  { stroke: '98', splice: 'EFPB', base: 'M-3 -4H3L-3 2V4H3', extra: 'M0 -1H3' },
  { stroke: 'CG', splice: '3948', base: 'M-3 -4V4H3V0H0', extra: 'M-3 -4H2' },
  { stroke: '86', splice: 'XMHK', base: 'M-3 4V0H3V-4H-3', extra: 'M-3 -4V-2' },
  { stroke: 'QO', splice: 'BCGS', base: 'M-3 -4H0V4M-3 2L3 -2', extra: 'M0 4H3' },
  { stroke: '7Z', splice: 'Z75J', base: 'M-3 -4V-1H3V4H-2', extra: 'M0 -1V2' },
] as const;

export const groupSize = glyphs.length / 2;

function* positions(): Generator<number, never> {
  const order = Array.from({ length: groupSize }, (_, i) => i);
  let firstRound = true;
  while (true) {
    for (let i = 0; i < groupSize; i++) {
      // The previous round's final glyph is still in the last slot. Skip it on the first draw.
      const end = i === 0 && !firstRound ? groupSize - 1 : groupSize;
      const pick = i + Math.floor(Math.random() * (end - i));
      const position = order[pick]!;
      order[pick] = order[i]!;
      order[i] = position;
      yield position;
    }
    firstRound = false;
  }
}

/** Decorative only. No setting value, length or account data enters the pattern. */
export function* hiddenPatterns(): Generator<readonly number[], never> {
  const left = positions();
  const right = positions();
  const phases = glyphs.map(({ splice }) => Math.floor(Math.random() * splice.length));
  while (true) {
    yield phases.slice();
    phases[left.next().value]!++;
    phases[groupSize + right.next().value]!++;
  }
}
