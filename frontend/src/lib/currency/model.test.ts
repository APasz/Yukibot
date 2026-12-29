import { describe, expect, it } from 'vitest';
import { comparisonTargets, movePin, togglePin } from '../comparisons';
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

  it('moves a pin to the target row and shifts intervening pins in order', () => {
    const saved = ['SEK', 'NOK', 'DKK'] as const;
    const next = movePin(saved, 0, 2, 'AUD');
    expect(next).toEqual(['NOK', 'DKK', 'SEK']);
    expect(movePin(next, 2, 0, 'AUD')).toEqual(saved);
    expect(saved).toEqual(['SEK', 'NOK', 'DKK']);
  });

  it('moves only visible pins, leaving the source in its saved slot', () => {
    const saved = ['SEK', 'AUD', 'NOK', 'DKK'] as const;
    expect(movePin(saved, 2, 0, 'AUD')).toEqual(['DKK', 'AUD', 'SEK', 'NOK']);
    expect(() => movePin(saved, 0, 3, 'AUD')).toThrow(RangeError);
    expect(() => movePin(saved, -1, 0, 'AUD')).toThrow(RangeError);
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
