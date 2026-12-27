import type { components } from '../../generated/api';

type Schemas = components['schemas'];
export type Configuration = Schemas['StandardDrinksConfiguration'];
export type Definition = Schemas['StandardDrinkDefinition'];
export type Calculation = Schemas['StandardDrinkCalculation'];
type DrinkRequest = Schemas['StandardDrinkRequest'];
type Drink = DrinkRequest['rows'][number];
export type Draft = { kind: Drink['kind'] } & { [Row in Drink as Row['kind']]: Row };
export type ExpressionField = 'volume_millilitres' | 'alcohol_by_volume_percent' | 'amount';

export function isExpressionField(
  draft: Draft | undefined,
  field: string | number | undefined,
): field is ExpressionField {
  return draft?.kind === 'beverage'
    ? field === 'volume_millilitres' || field === 'alcohol_by_volume_percent'
    : draft?.kind === 'standard_drinks' && field === 'amount';
}

export function newDrink(unit: string): Draft {
  return {
    kind: 'beverage',
    beverage: { kind: 'beverage', volume_millilitres: '0', alcohol_by_volume_percent: '0' },
    standard_drinks: { kind: 'standard_drinks', from_unit: unit, amount: '0' },
  };
}

/** Snapshot only the visible fields so hidden edits never enter a calculation. */
export function drinkRequest(unit: string, drafts: readonly Draft[]): DrinkRequest {
  return {
    display_unit: unit,
    rows: drafts.map((draft) => ({ ...draft[draft.kind] })),
  };
}

const compactUnits = ['US', 'UK', 'CH', 'JP', 'NO'];
const compactLimit = 5;

export function comparisonRows(config: Configuration, unit: string) {
  const definitions = config.definitions;
  if (definitions.length <= compactLimit) return definitions;
  const ordered = new Map(definitions.map((item) => [item.unit, item]));
  const priority = new Set([unit, config.default_unit, ...compactUnits, ...ordered.keys()]);
  return Array.from(priority, (code) => ordered.get(code))
    .filter((item) => item !== undefined)
    .slice(0, compactLimit);
}

const rounding = { maximumFractionDigits: 2, roundingMode: 'halfEven' } as const;
const decimal = new Intl.NumberFormat('en-AU', rounding);
const scientific = new Intl.NumberFormat('en-AU', { ...rounding, notation: 'scientific' });

function numberLabel(value: string): string {
  const amount = Number(value);
  if (amount === 0 && value.startsWith('0')) return '0';
  const format = amount >= 1e8 || amount < 0.01 ? scientific : decimal;
  // Let Intl round the original decimal. Binary floats can lose digits on either side of a tie.
  return format.format(value as `${number}`);
}

export function rangeLabel(range: Schemas['AlcoholAmountRange'] | null | undefined): string {
  if (!range) return '—';
  const lower = numberLabel(range.minimum);
  if (range.minimum === range.maximum) return lower;
  const upper = numberLabel(range.maximum);
  return lower === upper ? '≈' + lower : lower + '–' + upper;
}

export function gramLabel(definition: Definition): string {
  const { minimum_grams: minimum, maximum_grams: maximum } = definition;
  return minimum === null || maximum === null ? '—' : rangeLabel({ minimum, maximum });
}

const colours = ['accent', 'positive', 'info', 'warning', 'negative'];

export function rowColour(index: number): string {
  return 'var(--mod-' + colours[index % colours.length] + ')';
}
