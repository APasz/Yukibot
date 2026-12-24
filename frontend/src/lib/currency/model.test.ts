import { describe, expect, it } from 'vitest';
import { comparisonTargets, togglePin } from '../comparisons';
import { newDraft, type Configuration } from './model';

const options: Configuration['currencies'] = [
  { code: 'AUD', name: 'Australian dollar', symbol: 'A$' },
  { code: 'DKK', name: 'Danish krone', symbol: 'kr' },
  { code: 'NOK', name: 'Norwegian krone', symbol: 'kr' },
  { code: 'SEK', name: 'Swedish krona', symbol: 'kr' },
];

describe('currency comparisons', () => {
  it('starts with a distinct backup currency even for US accounts', () => {
    expect(newDraft({ default_source: 'USD', default_amount: '1' })).toEqual({
      source: 'USD',
      amount: '1',
      target: 'AUD',
    });
  });

  it('keeps the latest pin first and leaves the saved order untouched', () => {
    const saved = ['NOK', 'DKK'] as const;
    const next = togglePin(saved, 'SEK');
    expect(next).toEqual(['SEK', ...saved]);
    expect(togglePin(next, 'NOK')).toEqual(['SEK', 'DKK']);
    expect(saved).toEqual(['NOK', 'DKK']);
  });

  it('hides the source without losing a pin or combining currencies with the same symbol', () => {
    const pins = ['SEK', 'NOK'] as const;
    expect(comparisonTargets(options, 'SEK', pins).map((item) => item.code)).toEqual([
      'NOK',
      'AUD',
      'DKK',
    ]);
    expect(comparisonTargets(options, 'AUD', pins).map((item) => item.code)).toEqual([
      'SEK',
      'NOK',
      'DKK',
    ]);
  });
});
