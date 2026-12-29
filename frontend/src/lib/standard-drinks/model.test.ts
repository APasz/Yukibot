import { describe, expect, it } from 'vitest';
import { drinkRequest, isExpressionField, newDrink, rangeLabel } from './model';

describe('standard drinks', () => {
  it('only attaches validation messages to visible expression inputs', () => {
    const draft = newDrink('AU', 'beverage');
    expect(isExpressionField(draft, 'amount')).toBe(false);
    expect(isExpressionField(draft, 'volume_millilitres')).toBe(true);
    draft.kind = 'standard_drinks';
    expect(isExpressionField(draft, 'alcohol_by_volume_percent')).toBe(false);
    expect(isExpressionField(draft, 'amount')).toBe(true);
    expect(isExpressionField(draft, 'from_unit')).toBe(false);
    expect(isExpressionField(undefined, 'amount')).toBe(false);
  });

  it('starts with zeroed local drafts and submits only the selected expression in each row', () => {
    const first = newDrink('NO', 'beverage');
    const second = newDrink('NO');
    first.beverage.volume_millilitres = '150 + 30';
    expect(second.kind).toBe('standard_drinks');
    second.beverage.alcohol_by_volume_percent = 'invalid';
    const request = drinkRequest('CH', [first, second]);
    second.standard_drinks.amount = '2';
    expect(request).toEqual({
      display_unit: 'CH',
      rows: [
        { kind: 'beverage', volume_millilitres: '150 + 30', alcohol_by_volume_percent: '0' },
        { kind: 'standard_drinks', from_unit: 'NO', amount: '0' },
      ],
    });
    expect(drinkRequest('CH', [second]).rows[0]).toEqual(second.standard_drinks);
    expect(drinkRequest('CH', [second], '330 + 170').final_volume_millilitres).toBe('330 + 170');
  });

  it('distinguishes missing values, exact counts and ranges after rounding', () => {
    expect(rangeLabel(null)).toBe('—');
    expect(rangeLabel({ minimum: '0', maximum: '0' })).toBe('0');
    expect(rangeLabel({ minimum: '1.425', maximum: '1.425' })).toBe('1.42');
    expect(rangeLabel({ minimum: '1.425', maximum: '1.425000000000000001' })).toBe('1.42–1.43');
    expect(rangeLabel({ minimum: '1.12', maximum: '1.1201' })).toBe('≈1.12');
    expect(rangeLabel({ minimum: '0.714', maximum: '0.857' })).toBe('0.71–0.86');
    expect(rangeLabel({ minimum: '0.0001', maximum: '0.0001' })).toMatch(/^1e-4$/i);
    expect(rangeLabel({ minimum: '0E-30', maximum: '1E-345' })).toMatch(/^0–1e-345$/i);
  });
});
