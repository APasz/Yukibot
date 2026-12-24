import type { components } from '../../generated/api';

type Schemas = components['schemas'];
export type Currency = Schemas['Currency'];
export type Configuration = Schemas['CurrencyConfiguration'];
export type Comparison = Schemas['CurrencyComparison'];
export type CurrencyRequest = Schemas['CurrencyRequest'];
export type QuoteRequest = Schemas['CurrencyQuoteRequest'];

export function newDraft(
  config: Pick<Configuration, 'default_source' | 'default_amount'>,
): QuoteRequest {
  return {
    source: config.default_source,
    amount: config.default_amount,
    target: config.default_source === 'USD' ? 'AUD' : 'USD',
  };
}

export function togglePin(pins: readonly Currency[], code: Currency): Currency[] {
  return pins.includes(code) ? pins.filter((pin) => pin !== code) : [code, ...pins];
}

/** The source keeps its place in the saved order while hidden from the comparison. */
export function targetCurrencies(
  options: Configuration['currencies'],
  source: Currency,
  pins: readonly Currency[],
) {
  const byCode = new Map(options.map((item) => [item.code, item]));
  return Array.from(new Set([...pins, ...byCode.keys()]))
    .filter((code) => code !== source)
    .map((code) => {
      const item = byCode.get(code);
      if (!item) throw new Error('Unknown pinned currency ' + code);
      return item;
    });
}
