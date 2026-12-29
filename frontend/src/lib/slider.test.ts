import { expect, it } from 'vitest';
import { sliderDomain, type NumericScale } from './slider';

const scale: NumericScale = { min: -1.5, max: 1, step: 0.5 };

it('shares the full travel between handles with independent limits and steps', () => {
  const upper: NumericScale = { min: 0, max: 2.25, step: 'any' };
  expect(sliderDomain([scale, upper])).toEqual({ start: -1.5, span: 3.75 });
});

it('allows a fixed endpoint only when the track has a span', () => {
  const fixed = { min: 2, max: 2, step: 1 };
  expect(sliderDomain([fixed])).toBeUndefined();
  expect(sliderDomain([scale, fixed])).toEqual({ start: -1.5, span: 3.5 });
});

it.each([
  { min: undefined },
  { max: undefined },
  { min: NaN },
  { min: 2 },
  { max: Number.MAX_SAFE_INTEGER + 1 },
  { step: 0 },
  { step: Infinity },
])('disables a range when either handle has unusable limits %o', (limits) => {
  const invalid = { ...scale, ...limits };
  expect(sliderDomain([invalid, scale])).toBeUndefined();
  expect(sliderDomain([scale, invalid])).toBeUndefined();
});
