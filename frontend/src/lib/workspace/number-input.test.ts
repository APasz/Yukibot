// @vitest-environment jsdom
import { expect, it } from 'vitest';
import { readNumber, showNumber } from './number-input';

it('distinguishes cleared, zero and underflowing numeric input', () => {
  const input = document.createElement('input');
  input.type = 'number';
  expect(readNumber(input)).toBeNull();
  input.value = '0e-999';
  expect(readNumber(input)).toBe(0);
  input.value = '1e-999';
  expect(readNumber(input)).toBeNaN();
  showNumber(NaN)(input);
  expect(input.value).toBe('1e-999');
});

it('rejects underflow when converting a percentage to a multiplier', () => {
  const input = document.createElement('input');
  input.type = 'number';
  input.value = '5e-324';
  expect(readNumber(input)).toBe(Number.MIN_VALUE);
  expect(readNumber(input, 100)).toBeNaN();
  document.body.append(input);
  input.focus();
  showNumber(NaN)(input);
  expect(input.value).toBe('5e-324');
  input.remove();
  input.value = '25';
  expect(readNumber(input, 100)).toBe(0.25);
});
