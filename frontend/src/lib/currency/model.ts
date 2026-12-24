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
