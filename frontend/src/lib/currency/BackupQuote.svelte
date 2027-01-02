<script lang="ts">
  import ErrorToast from '../notifications/ErrorToast.svelte';
  import { onDestroy } from 'svelte';
  import Icon from '../Icon.svelte';
  import { api, errorMessage, readSignal, validatedData } from '../api';
  import { usePortalClock } from '../portal-clock';
  import {
    rateLabels,
    type Configuration,
    type Currency,
    type CurrencyRequest,
    type QuoteRequest,
  } from './model';

  let {
    config,
    request,
    target = $bindable(),
    summary,
    disabled,
  }: {
    config: Configuration;
    request: CurrencyRequest;
    target: Currency;
    summary: string | null;
    disabled: boolean;
  } = $props();

  const clock = usePortalClock();
  const source = $derived(request.source);
  const targets = $derived(config.currencies.filter((item) => item.code !== source));
  let pending = $state(false);
  const body = $derived({ ...request, target });
  let receipt = $state.raw<{ input: QuoteRequest; message: string; failed: boolean }>();
  const lifetime = new AbortController();
  onDestroy(() => lifetime.abort());

  async function fetchQuote() {
    const input = body;
    if (pending || disabled) return;
    pending = true;
    receipt = undefined;
    try {
      const { amount, rate } = validatedData(
        await api.POST('/api/currency/quote', {
          body: input,
          signal: readSignal(lifetime.signal, 45000),
        }),
      );
      const detail = rate ? rateLabels(rate, clock()).summary : 'No exchange required.';
      receipt = { input, message: `${amount} ${input.target} · ${detail}`, failed: false };
    } catch (error) {
      if (!lifetime.signal.aborted) receipt = { input, message: errorMessage(error), failed: true };
    } finally {
      pending = false;
    }
  }
</script>

{#if summary}
  <section aria-label="Backup quote">
    <div class="details">
      <strong><Icon name="alert" />{summary}</strong>
      {config.daily_call_limit} shared requests per UTC day · Quotes last {config.quote_hours}h
    </div>
    <div class="quote">
      {source}<Icon name="right" />
      <select aria-label="Backup currency" bind:value={target}>
        {#each targets as { code } (code)}<option value={code}>{code}</option>{/each}
      </select>
      <button disabled={disabled || pending} onclick={fetchQuote}>
        <Icon name={pending ? 'spinner' : 'download'} spin={pending} />{pending
          ? 'Fetching…'
          : 'Fetch quote'}
      </button>
    </div>
    {#if receipt && receipt.input === body}
      {#if receipt.failed}
        <ErrorToast title="Backup quote" message={receipt.message} />
      {:else}
        <div class="notice" role="status">{receipt.message}</div>
      {/if}
    {/if}
  </section>
{/if}

<style>
  section {
    display: flex;
    flex-wrap: wrap;
    color: var(--mod-warning-text);
    background: var(--mod-warning-surface);
    border-bottom: 1px solid var(--mod-warning-border);
  }
  .details {
    flex: 2 1 310px;
    padding: 9px 12px;
    font-size: 0.72rem;
    text-wrap: balance;
  }
  strong,
  .quote {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 0.8rem;
  }
  strong :global(svg) {
    color: var(--mod-warning);
  }
  .quote {
    flex: 1 1 274px;
    padding-left: 12px;
    font-weight: 600;
    border-left: 1px solid var(--mod-warning-border);
  }
  select,
  button {
    background: transparent;
    align-self: stretch;
    border: 0;
    --focus-outline-offset: -2px;
  }
  select {
    flex: 1;
    min-width: 60px;
    padding-inline: 4px;
  }
  button {
    border-left: 1px solid var(--mod-warning-border);
    color: inherit;
    font-size: 0.75rem;
    background: var(--mod-warning-dark);
  }
  .notice {
    flex-basis: 100%;
  }
  @container (max-width:585px) {
    .details {
      flex-basis: 100%;
    }
    .quote {
      border-left: 0;
      border-top: 1px solid var(--mod-warning-border);
    }
  }
</style>
