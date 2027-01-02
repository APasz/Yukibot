import type { components } from '../../generated/api';
import type { PortalClock } from '../portal-clock';

type Schemas = components['schemas'];
export type Currency = Schemas['Currency'];
export type Configuration = Schemas['CurrencyConfiguration'];
export type Comparison = Schemas['CurrencyComparison'];
export type CurrencyRequest = Schemas['CurrencyRequest'];
export type QuoteRequest = Schemas['CurrencyQuoteRequest'];

export function rateLabels(rate: Comparison['rate'], clock: PortalClock) {
  if (!rate) return { stamp: 'No rates', summary: 'Reference rates are unavailable.' };
  const { provider, as_of, stale_days } = rate;
  if (!as_of) return { stamp: provider, summary: provider };
  const date = clock.date(as_of);
  const age = stale_days === null ? null : `${stale_days} days old`;
  return {
    stamp: `${provider} · ${age ?? date}`,
    summary: `${provider} rates as of ${date}${age ? ' · ' + age : ''}`,
  };
}

export function newDraft(
  config: Pick<Configuration, 'default_source' | 'default_amount'>,
): QuoteRequest {
  return {
    source: config.default_source,
    amount: config.default_amount,
    target: config.default_source === 'USD' ? 'AUD' : 'USD',
  };
}
