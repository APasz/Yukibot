<script lang="ts">
  import FieldError from '../FieldError.svelte';
  import { getAbortSignal, onDestroy } from 'svelte';
  import CalculatorDialog, {
    calculatorDebounceMs,
    expressionInput,
    restoreFocus,
  } from '../CalculatorDialog.svelte';
  import Icon from '../Icon.svelte';
  import { api, ApiError, readSignal, requireData, validatedData } from '../api';
  import { pause } from '../async';
  import { saveSettings } from '../user-settings-api';
  import type { SettingsSaved } from '../user-settings';
  import { comparisonTargets, movePin, togglePin } from '../comparisons';
  import { trackRowDrag } from '../row-drag';
  import BackupQuote from './BackupQuote.svelte';
  import {
    newDraft,
    type Comparison,
    type Configuration,
    type Currency,
    type CurrencyRequest,
    type QuoteRequest,
  } from './model';

  let { onclose, onSettingsSaved }: { onclose: () => void; onSettingsSaved?: SettingsSaved } =
    $props();

  let config = $state.raw<Configuration>();
  let profile = $derived(config?.profile);
  let draft = $state<QuoteRequest>();
  let editor = $state<HTMLInputElement>();
  let selectorWidth = $state(0);
  let opening = $state.raw<{ input: CurrencyRequest; refresh: boolean }>();
  let latest = $state.raw<{ input: CurrencyRequest; data: Comparison }>();
  let failure = $state.raw<unknown>();
  let lengthIssue = $state<string>();
  let pinFailure = $state.raw<unknown>();
  let pinOperation = $state<Currency | 'reload'>();
  let drag = $state<{ from: number; over?: number; cancel: () => void }>();
  let retries = $state(0);
  const issueId = $props.id();
  const source = $derived(draft?.source);
  // Keep the quote target out of the daily comparison's reactive dependencies.
  const request = $derived(draft && { source: draft.source, amount: draft.amount });
  const busy = $derived(pinOperation !== undefined);
  // The provider and unit rates remain valid while a new amount is being entered.
  const rates = $derived(latest?.data);
  const current = $derived(!lengthIssue && latest?.input === request);
  const comparison = $derived(current ? rates : undefined);
  const invalid = $derived(
    lengthIssue ?? (failure instanceof ApiError && failure.status === 422 ? failure.message : null),
  );
  const pins = $derived(profile?.values.pinned_currencies ?? []);
  const visiblePins = $derived(pins.filter((code) => code !== source));
  const pinsDisabled = $derived(busy || !!pinFailure);
  const targets = $derived(
    config && source ? comparisonTargets(config.currencies, source, pins) : [],
  );
  const values = $derived(new Map(rates?.rows.map((row) => [row.code, row])));
  const sameSource = $derived(latest?.input.source === source);
  const pending = $derived(!comparison && !failure && !invalid);

  async function configuration(signal?: AbortSignal) {
    return requireData(await api.GET('/api/currency/config', { signal: readSignal(signal) }));
  }

  function changeSource(next: Currency | undefined) {
    if (!draft || !next) return;
    drag?.cancel();
    if (next === draft.target) draft.target = draft.source;
    draft.source = next;
  }

  function reset() {
    if (!config) return;
    drag?.cancel();
    lengthIssue = undefined;
    draft = newDraft(config);
    editor?.focus();
    editor?.select();
    editor?.closest('.entry')?.scrollIntoView({ block: 'start' });
  }

  $effect(() => {
    retries;
    const signal = getAbortSignal();
    const body = request;
    failure = undefined;
    async function load() {
      try {
        if (!body) {
          const data = await configuration(signal);
          if (signal.aborted) return;
          config = data;
          draft = newDraft(data);
          if (request) {
            opening = { input: request, refresh: data.refresh_required };
            if (data.cached) latest = { input: request, data: data.cached };
          }
          return;
        }
        if (body === opening?.input) {
          if (!opening.refresh) return;
        } else {
          await pause(calculatorDebounceMs, signal);
        }
        if (signal.aborted) return;
        const data = validatedData(
          await api.POST('/api/currency/calculate', { body, signal: readSignal(signal) }),
        );
        if (!signal.aborted) latest = { input: body, data };
      } catch (error) {
        if (!signal.aborted) failure = error;
      }
    }
    void load();
  });

  async function savePins(code: Currency, next: Currency[]) {
    if (!profile || pinsDisabled || drag) return;
    const { values, revision } = profile;
    const focus = document.activeElement;
    pinOperation = code;
    try {
      const saved = await saveSettings(
        { revision, values: { ...values, pinned_currencies: next } },
        onSettingsSaved,
      );
      profile = saved.profile;
    } catch (error) {
      pinFailure = error;
    } finally {
      pinOperation = undefined;
    }
    if (!pinFailure) await restoreFocus(focus);
  }

  function reorder(from: number, to: number) {
    const code = visiblePins[from];
    if (!code || !visiblePins[to] || from === to) return;
    void savePins(code, movePin(pins, from, to, source));
  }

  function startDrag(event: PointerEvent & { currentTarget: HTMLTableRowElement }) {
    if (drag || !event.isPrimary || event.button !== 0) return;
    // Keep the pin control clickable and the numeric text selectable.
    if (event.target instanceof Element && event.target.closest('button, td span')) return;
    const from = event.currentTarget.sectionRowIndex;
    const cancel = trackRowDrag(event, {
      viewport: event.currentTarget.closest('.dialog-body'),
      count: visiblePins.length,
      preview: (over) => {
        if (drag) drag.over = over;
      },
      finish: (to) => {
        drag = undefined;
        if (to !== undefined) reorder(from, to);
      },
    });
    drag = { from, cancel };
  }

  onDestroy(() => drag?.cancel());

  function moveWithKeys(event: KeyboardEvent, from: number) {
    if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
    event.preventDefault();
    reorder(from, from + (event.key === 'ArrowUp' ? -1 : 1));
  }

  async function retry() {
    if (!pinFailure) {
      retries++;
      return;
    }
    if (busy) return;
    pinOperation = 'reload';
    try {
      config = await configuration();
      pinFailure = undefined;
    } catch (error) {
      pinFailure = error;
    } finally {
      pinOperation = undefined;
    }
  }
</script>

<CalculatorDialog
  title="Currency"
  icon="currency_exchange"
  {onclose}
  {busy}
  reset={config && reset}
  failure={pinFailure ?? (invalid ? undefined : failure)}
  {retry}
  retryLabel={pinFailure ? 'Reload pins' : 'Retry'}
>
  {#snippet status()}
    {#if rates}
      <span class="stamp" class:warning={rates.needs_backup} data-tooltip={rates.summary}>
        {rates.stamp}
      </span>
    {:else if config && pending}
      <span class="stamp loading" role="status">Loading rates…</span>
    {/if}
  {/snippet}
  {#if config && draft}
    <div class="calculator">
      <div class="field-grid entry validated-fields">
        <label class="field-cell">
          <span class="field-label">From</span>
          <select bind:value={() => source, changeSource} bind:clientWidth={selectorWidth}>
            {#each config.currencies as item (item.code)}
              <option value={item.code}
                >{selectorWidth >= 210 ? item.code + ' · ' + item.name : item.code}</option
              >
            {/each}
          </select>
        </label>
        <label class="field-cell">
          <span class="field-label">Amount</span>
          <input
            bind:this={editor}
            bind:value={draft.amount}
            {...expressionInput(config.max_expression_length, (issue) => (lengthIssue = issue))}
            data-tooltip="Enter an amount. You can add or subtract once, as in 10+2 or 10-5%."
            autocomplete="off"
            spellcheck={false}
            aria-invalid={!!invalid}
            aria-describedby={invalid ? issueId : undefined}
            onfocus={() => editor?.select()}
          />
        </label>
        {#if invalid}<FieldError id={issueId} message={invalid} />{/if}
        <div class="field-cell subtotal">
          <span class="field-label">{comparison?.adjusted ? 'After adjustment' : 'Total'}</span>
          <strong aria-live="polite" aria-busy={pending}>
            {comparison ? comparison.total + ' ' + source : '—'}
          </strong>
        </div>
      </div>
      {#if rates?.needs_backup && request}
        <BackupQuote
          {config}
          {request}
          bind:target={draft.target}
          summary={rates.summary}
          disabled={!comparison}
        />
      {/if}
      <table aria-label="Converted amounts" aria-busy={pending}>
        <colgroup><col /><col class="unit" /><col class="converted" /><col class="pin" /></colgroup>
        <thead
          ><tr>
            <th scope="col">Currency</th><th class="unit" scope="col">Per 1 {source}</th>
            <th scope="col">Converted amount</th><th scope="col" aria-label="Pin"></th>
          </tr></thead
        >
        <tbody>
          {#each targets as { code, symbol, name }, index (code)}
            {@const pinned = index < visiblePins.length}
            {@const movable = pinned && visiblePins.length > 1}
            {@const draggable = movable && !pinsDisabled}
            {@const label = (pinned ? 'Unpin ' : 'Pin ') + code}
            {@const row = values.get(code)}
            <tr
              class:pinned
              class:draggable
              class:dragging={drag?.from === index && drag.over !== undefined}
              class:drop-before={drag?.over === index && index < drag.from}
              class:drop-after={drag?.over === index && index > drag.from}
              onpointerdown={draggable ? startDrag : undefined}
            >
              <th scope="row"
                ><div class="identity">
                  <span class="symbol" class:long={symbol.length > 2}>{symbol}</span>
                  <strong>{code}</strong><span class="name">{name}</span>
                  {#if movable}<Icon name="grip" />{/if}
                </div></th
              >
              <td class="unit"><span>{sameSource ? (row?.per_unit ?? '—') : '—'}</span></td>
              <td class="converted"><span>{current ? (row?.amount ?? '—') : '—'}</span></td>
              <td class="pin">
                <button
                  aria-label={label}
                  aria-pressed={pinned}
                  aria-keyshortcuts={movable ? 'Alt+ArrowUp Alt+ArrowDown' : undefined}
                  data-tooltip={movable ? label + ' · Alt + ↑/↓ to reorder' : undefined}
                  disabled={pinsDisabled}
                  onkeydown={movable ? (event) => moveWithKeys(event, index) : undefined}
                  onclick={() => savePins(code, togglePin(pins, code))}
                >
                  <Icon
                    name={pinOperation === code ? 'spinner' : 'pin'}
                    spin={pinOperation === code}
                  />
                </button>
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {:else if !failure}
    <div class="notice" role="status"><Icon name="spinner" spin /> Loading currencies…</div>
  {/if}
</CalculatorDialog>

<style>
  .stamp {
    display: flex;
    align-items: center;
    gap: 8px;
    padding-inline: var(--panel-padding);
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .stamp::before {
    content: '';
    width: 6px;
    height: 6px;
    background: var(--mod-positive);
  }
  .stamp.warning {
    color: var(--mod-warning-text);
  }
  .stamp.warning::before {
    background: var(--mod-warning);
  }
  .stamp.loading::before {
    background: currentColor;
  }
  .calculator {
    container-type: inline-size;
    font-variant-numeric: tabular-nums;
    --row-height: 44px;
    --inset: var(--panel-padding);
  }
  .entry {
    grid-template-columns: minmax(0, 1.15fr) repeat(2, minmax(0, 1fr));
    border-bottom: 1px solid var(--mod-border);
  }
  .field-cell {
    align-content: center;
    padding-block: 3px;
  }
  .field-cell .field-label,
  .field-cell input,
  .field-cell select {
    padding-inline: var(--inset);
  }
  .field-cell select {
    font-size: 0.875rem;
  }
  .field-cell input,
  .subtotal strong {
    font-size: 1.25rem;
    letter-spacing: -0.02em;
    padding-block: 3px;
  }
  .subtotal {
    background: var(--mod-accent-wash);
    text-align: right;
  }
  .subtotal strong {
    color: var(--mod-accent-text);
    font-weight: 750;
    padding-inline: var(--inset);
    line-height: 1.7;
  }
  table {
    table-layout: fixed;
  }
  col.unit {
    width: 21%;
  }
  col.converted {
    width: 27%;
  }
  col.pin {
    width: var(--row-height);
  }
  th,
  td {
    padding: 0 var(--inset);
    white-space: normal;
    text-align: right;
  }
  thead th {
    background: var(--mod-card-2);
    font-size: 0.75rem;
    font-weight: 600;
    padding-block: 9px;
  }
  th:first-child {
    text-align: left;
    padding-left: var(--inset);
  }
  tbody th:first-child,
  td.pin {
    padding: 0;
  }
  .identity {
    display: flex;
    align-items: center;
    gap: 11px;
  }
  .symbol {
    display: grid;
    place-items: center;
    flex: none;
    align-self: stretch;
    width: var(--row-height);
    min-height: var(--row-height);
    background: var(--mod-card-2);
    color: var(--mod-muted);
    font-weight: 650;
    font-size: 0.94rem;
  }
  .symbol.long,
  .name,
  td.unit {
    font-size: 0.75rem;
  }
  .name,
  td.unit {
    font-weight: 400;
    color: var(--mod-muted);
  }
  td.converted {
    font-size: 0.94rem;
    font-weight: 700;
  }
  .pin button {
    width: 100%;
    min-height: var(--row-height);
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--mod-muted);
    vertical-align: middle;
    --focus-outline-offset: -2px;
  }
  .pin button:enabled:hover {
    color: var(--mod-accent-text);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .pin :global(svg) {
    width: 15px;
    height: 15px;
  }
  .pinned {
    background: var(--mod-accent-wash);
  }
  .pinned strong,
  .pinned .converted,
  .pinned .pin button,
  .pinned .symbol {
    color: var(--mod-accent-text);
  }
  .pinned .symbol {
    background: var(--mod-accent-surface);
  }
  .pinned .pin button:enabled :global(svg) {
    fill: var(--mod-accent);
  }
  .identity :global(svg) {
    margin-left: auto;
    width: 18px;
    height: 18px;
    stroke-width: 3;
    flex: none;
    color: var(--mod-muted);
  }
  .draggable {
    cursor: grab;
  }
  .draggable td span {
    cursor: text;
  }
  .draggable .identity {
    touch-action: none;
    user-select: none;
  }
  .draggable:active {
    cursor: grabbing;
  }
  .dragging {
    opacity: 0.5;
  }
  .drop-before > *,
  .drop-before .symbol {
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .drop-after > *,
  .drop-after .symbol {
    box-shadow: inset 0 -2px var(--mod-accent);
  }
  tbody tr:hover {
    background: var(--mod-card-2);
  }
  @container (max-width:585px) {
    .entry,
    table {
      --inset: 10px;
    }
    .name {
      display: none;
    }
    col.converted {
      width: 33%;
    }
    col.unit {
      width: 24%;
    }
    .field-cell input,
    .subtotal strong {
      font-size: 1.065rem;
    }
  }
  @container (max-width:465px) {
    .entry {
      grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr);
    }
    .subtotal {
      grid-column: 1/-1;
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .subtotal .field-label,
    .subtotal strong {
      padding-block: 0;
    }
    .subtotal .field-label {
      flex-shrink: 0;
      max-width: 45%;
    }
    .subtotal strong {
      font-size: 1rem;
    }
    .identity {
      gap: 8px;
    }
    .unit {
      display: none;
    }
    col.converted {
      width: 45%;
    }
    td.converted {
      font-size: 0.875rem;
    }
  }
  @container (max-width:360px) {
    thead th {
      font-size: 0.6875rem;
      padding-inline: 5px;
    }
    td.converted {
      padding-inline: 2px;
    }
  }
  @media (max-width: 500px) {
    .stamp {
      max-width: 8em;
      line-height: 1.3;
      text-wrap: balance;
      gap: 5px;
      padding-inline: 7px;
      font-size: 0.68rem;
    }
    .stamp::before {
      display: none;
    }
  }
</style>
