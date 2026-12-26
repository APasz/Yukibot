import { expect, it } from 'vitest';
import { clientChanges } from './workshop';

const largest = '18446744073709551615';

it('preserves client ID precision and order across paste formats', () => {
  const saved = [largest, '100'];
  expect(clientChanges(` ${largest},\n100 `, saved)).toMatchObject({ ids: saved, changed: false });
  expect(clientChanges(`100  ${largest}`, saved)).toEqual({
    ids: ['100', largest],
    added: 0,
    removed: 0,
    changed: true,
    problem: '',
  });
  expect(clientChanges('100,200\n300', saved)).toMatchObject({ added: 2, removed: 1 });
});

it('distinguishes clearing all downloads from an incomplete or duplicate list', () => {
  expect(clientChanges('  ', ['200'])).toMatchObject({ ids: [], removed: 1, problem: '' });
  expect(clientChanges(',', ['200']).problem).toBeTruthy();
  expect(clientChanges('200, 300,200', []).problem).toBeTruthy();
});
