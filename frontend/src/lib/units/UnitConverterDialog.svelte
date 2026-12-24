<script lang="ts">
  import { getAbortSignal } from 'svelte';
  import CalculatorDialog, {
    calculatorDebounceMs,
    expressionInput,
    restoreFocus,
  } from '../CalculatorDialog.svelte';
  import CalculatorClipboard from '../CalculatorClipboard.svelte';
  import FieldError from '../FieldError.svelte';
  import Icon from '../Icon.svelte';
  import Search from '../workspace/ConsoleSearch.svelte';
  import { api, ApiError, readSignal, requireData, validatedData } from '../api';
  import { pause } from '../async';
  import { comparisonTargets, togglePin } from '../comparisons';
  import { saveSettings } from '../user-settings-api';
  import type { SettingsSaved } from '../user-settings';
  import {
    filterUnits,
    groupBySystem,
    updateCategory,
    type Calculation,
    type Configuration,
    type Preferences,
    type Unit,
    type UnitRequest,
  } from './model';

  let { onclose, onSettingsSaved }: { onclose: () => void; onSettingsSaved?: SettingsSaved } =
    $props();
  const id = $props.id();
  let config = $state.raw<Configuration>();
  let profile = $derived(config?.profile);
  let saving = $state.raw<Preferences>();
  const settings = $derived(saving ?? profile?.values.unit_converter);
  let category = $derived(config?.default_category);
  let amount = $derived(config?.default_amount ?? '');
  let lengthIssue = $state<string>();
  let search = $state('');
  let system = $state<Unit['system'] | ''>('');
  let onlyPins = $state(false);
  let container = $state<HTMLDivElement>();
  let headerHeight = $state(0);
  let editor = $state<HTMLInputElement>();
  let filterInput = $state<HTMLInputElement>();
  let clipboard = $state<CalculatorClipboard>();
  let reloading = $state(false);
  let saveFailure = $state.raw<unknown>();
  let failure = $state.raw<unknown>();
  let retries = $state(0);
  let latest = $state.raw<{ input: UnitRequest; data: Calculation }>();
  let previousAmount: string | undefined;

  const busy = $derived(!!saving || reloading);
  const locked = $derived(busy || !!saveFailure);
  const group = $derived(config?.categories.find((item) => item.category === category));
  const systems = $derived(groupBySystem(group?.units ?? []));
  const preferences = $derived(settings?.categories.find((item) => item.category === category));
  const pins = $derived(preferences?.pinned ?? []);
  const sourceCode = $derived(preferences?.source ?? group?.default_source);
  const source = $derived(group?.units.find((unit) => unit.code === sourceCode));
  const digits = $derived(settings?.significant_figures);
  const targets = $derived(
    group && source ? comparisonTargets(group.units, source.code, pins) : [],
  );
  const visible = $derived(filterUnits(targets, search, system, onlyPins ? pins : undefined));
  const request = $derived<UnitRequest | undefined>(
    category && sourceCode && digits
      ? { category, source: sourceCode, amount, significant_figures: digits }
      : undefined,
  );
  const result = $derived(!lengthIssue && latest?.input === request ? latest?.data : undefined);
  const rows = $derived(new Map(result?.rows.map((row) => [row.code, row])));
  const amountIssue = $derived(
    lengthIssue ??
      (failure instanceof ApiError && failure.status === 422
        ? failure.issues.find((issue) => issue.path.at(-1) === 'amount')?.message
        : undefined),
  );
  const pending = $derived(!result && !failure && !amountIssue);

  async function configuration(signal?: AbortSignal) {
    return requireData(await api.GET('/api/units/config', { signal: readSignal(signal) }));
  }

  $effect(() => {
    retries;
    const signal = getAbortSignal();
    const body = request;
    const editing = previousAmount !== undefined && previousAmount !== body?.amount;
    previousAmount = body?.amount;
    failure = undefined;
    async function calculate() {
      try {
        if (!body) {
          const data = await configuration(signal);
          if (!signal.aborted) config = data;
          return;
        }
        if (editing) await pause(calculatorDebounceMs, signal);
        if (signal.aborted) return;
        const data = validatedData(
          await api.POST('/api/units/calculate', { body, signal: readSignal(signal) }),
        );
        if (!signal.aborted) latest = { input: body, data };
      } catch (error) {
        if (!signal.aborted) failure = error;
      }
    }
    void calculate();
  });

  function showFirstRow() {
    container?.closest('.dialog-body')?.scrollTo({ top: 0 });
  }

  $effect(() => {
    category;
    search;
    system;
    onlyPins;
    showFirstRow();
  });

  function clearFilters() {
    search = '';
    system = '';
    onlyPins = false;
  }

  function reset() {
    if (!config) return;
    category = config.default_category;
    amount = config.default_amount;
    lengthIssue = undefined;
    clearFilters();
    showFirstRow();
    editor?.focus();
    editor?.select();
  }

  async function save(next: Preferences) {
    if (!profile || locked) return;
    const { values, revision } = profile;
    const focus = document.activeElement;
    saving = next;
    try {
      const saved = await saveSettings(
        { revision, values: { ...values, unit_converter: next } },
        onSettingsSaved,
      );
      profile = saved.profile;
    } catch (error) {
      saveFailure = error;
    } finally {
      saving = undefined;
    }
    if (!saveFailure) await restoreFocus(focus?.isConnected ? focus : (filterInput ?? null));
  }

  function changeSource(code: string) {
    if (!settings || !category || code === sourceCode) return;
    void save(updateCategory(settings, category, { source: code }));
    showFirstRow();
  }

  function setPin(code: string) {
    if (!settings || !category) return;
    const pinned = togglePin(pins, code);
    if (pinned[0] === code) showFirstRow();
    void save(updateCategory(settings, category, { pinned }));
  }

  async function retry() {
    if (!saveFailure) {
      retries++;
      return;
    }
    reloading = true;
    try {
      const fresh = await configuration();
      profile = fresh.profile;
      saveFailure = undefined;
    } catch (error) {
      saveFailure = error;
    } finally {
      reloading = false;
    }
  }
</script>

<CalculatorDialog
  title="Unit converter"
  icon="straighten"
  {onclose}
  {busy}
  reset={config && reset}
  failure={saveFailure ?? (amountIssue ? undefined : failure)}
  {retry}
  retryLabel={saveFailure ? 'Reload preferences' : 'Retry'}
>
  {#snippet status()}
    {#if config && settings}
      {@const current = settings}
      <select
        class="digits"
        title="Display precision in significant figures"
        aria-label="Significant figures"
        disabled={locked}
        bind:value={
          () => current.significant_figures,
          (value: number) => void save({ ...current, significant_figures: value })
        }
      >
        {#each Array(config.max_significant_figures) as _, index}
          <option value={index + 1}>{index + 1} sig. figs.</option>
        {/each}
      </select>
    {/if}
  {/snippet}
  {#if config && group && source && settings}
    {@const labels = config.systems}
    {@const selected = source.code}
    <div class="converter validated-fields" bind:this={container}>
      <div class="top" bind:clientHeight={headerHeight}>
        <div class="field-grid inputs">
          <label class="field-cell category">
            <span class="field-label">Category</span>
            <select bind:value={category} onchange={clearFilters}>
              {#each config.categories as option}
                <option value={option.category}>{option.name}</option>
              {/each}
            </select>
          </label>
          <label class="field-cell unitpick">
            <span class="field-label">From</span>
            <span class="chosen" aria-hidden="true">{source.name}<Icon name="chevron-down" /></span>
            <select disabled={locked} bind:value={() => selected, changeSource}>
              {#each systems as [key, units]}
                <optgroup label={labels[key]}>
                  {#each units as unit}
                    <option value={unit.code}>{unit.name} ({unit.symbol})</option>
                  {/each}
                </optgroup>
              {/each}
            </select>
          </label>
          <div class="field-cell amount">
            <label class="field-label" for={id}>Amount</label>
            <input
              {id}
              bind:this={editor}
              bind:value={amount}
              {...expressionInput(config.max_expression_length, (issue) => (lengthIssue = issue))}
              autocomplete="off"
              spellcheck="false"
              title="Enter a number or expression, e.g. (2 + 3) × 4 or 750 + 20%."
              aria-invalid={!!amountIssue}
              aria-describedby={amountIssue ? id + '-error' : undefined}
              onfocus={() => editor?.select()}
            />
            {#if amountIssue}<FieldError id={id + '-error'} message={amountIssue} />{/if}
          </div>
          <div class="field-cell subtotal">
            <span class="field-label">Total</span>
            <strong class="value" aria-live="polite" aria-busy={pending}>
              {result ? rows.get(source.code)?.amount + ' ' + source.symbol : '—'}
            </strong>
          </div>
        </div>
        <div class="tools">
          <Search
            label="Filter results"
            placeholder="Unit or symbol"
            bind:input={filterInput}
            bind:value={search}
            count={visible.length}
          />
          <select aria-label="Filter by system" bind:value={system}>
            <option value="">All systems</option>
            {#each systems.keys() as key}<option value={key}>{labels[key]}</option>{/each}
          </select>
          <button
            class="only"
            aria-pressed={onlyPins}
            title="Only show pinned units"
            aria-label="Only show pinned units"
            onclick={() => (onlyPins = !onlyPins)}
          >
            <Icon name="pin" /><span>Pinned</span>
          </button>
        </div>
        <CalculatorClipboard bind:this={clipboard} {result} label="value" />
        <div class="headings" aria-hidden="true">
          <span>Unit</span><span class="system">System</span><span>Converted amount</span>
        </div>
      </div>
      <div
        class="results"
        style:--header-height="{headerHeight}px"
        role="group"
        aria-label="Converted amounts"
        aria-busy={pending}
      >
        {#each visible as unit (unit.code)}
          {@const pinned = pins.includes(unit.code)}
          {@const row = rows.get(unit.code)}
          {@const copied = clipboard?.copied(unit.code)}
          {@const pinLabel = (pinned ? 'Unpin ' : 'Pin ') + unit.name}
          {@const promote = 'Use ' + unit.name + ' as source'}
          <div class="row" class:pinned>
            <button
              class="identity"
              aria-label={promote}
              title={promote + ' and keep the amount'}
              disabled={locked}
              onclick={() => {
                editor?.focus();
                changeSource(unit.code);
              }}
            >
              <span class="tile" class:small={unit.symbol.length > 3}>{unit.symbol}</span>
              <span>{unit.name}<small>{labels[unit.system]}</small></span>
            </button>
            <span class="system">{labels[unit.system]}</span>
            <button
              class="copy"
              class:copied
              disabled={!row?.copy_value}
              title={row?.copy_value ? 'Copy ' + row.copy_value : undefined}
              aria-label={'Copy ' + unit.name}
              aria-describedby={id + '-' + unit.code}
              onclick={() => row?.copy_value && clipboard?.copy(unit.code, row.copy_value)}
            >
              <span id={id + '-' + unit.code} class="value"
                >{row?.amount ?? '—'}{#if row}{' '}<span class="symbol">{unit.symbol}</span
                  >{/if}</span
              >
              <Icon name={copied ? 'check' : 'copy'} />
            </button>
            <button
              class="pin"
              title={pinLabel}
              aria-label={pinLabel}
              aria-pressed={pinned}
              disabled={locked}
              onclick={() => setPin(unit.code)}
            >
              <Icon name="pin" />
            </button>
          </div>
        {:else}
          <div class="empty">
            No matching units<button
              onclick={() => {
                clearFilters();
                filterInput?.focus();
              }}>Clear filters</button
            >
          </div>
        {/each}
      </div>
    </div>
  {:else if !failure}
    <div class="notice" role="status"><Icon name="spinner" spin /> Loading units…</div>
  {/if}
</CalculatorDialog>

<style>
  .converter {
    --inset: var(--panel-padding);
    --action: 44px;
    --columns: minmax(0, 2fr) minmax(0, 1fr) minmax(0, 3fr) var(--action);
    container-type: inline-size;
    font-variant-numeric: tabular-nums;
    font-size: 0.82rem;
    --focus-outline-offset: -2px;
  }
  .digits {
    background: transparent;
    width: auto;
    padding-inline: 12px 6px;
    margin-inline-end: 8px;
    color: var(--mod-muted);
    font-size: 0.75rem;
    font-weight: 600;
    border: 0;
    outline-offset: -3px;
  }
  .top {
    position: sticky;
    z-index: 1;
    top: 0;
    background: var(--mod-card);
  }
  .inputs {
    grid-template-columns: minmax(0, 0.92fr) minmax(0, 1.15fr) minmax(0, 1fr) minmax(0, 1fr);
  }
  .inputs,
  .tools,
  .headings {
    border-bottom: 1px solid var(--mod-border);
  }
  .amount:has([aria-invalid='true']) {
    box-shadow: inset 3px 0 var(--mod-negative);
  }
  .inputs .field-cell {
    padding-block: 3px;
    align-content: center;
  }
  .field-cell select,
  .field-cell .field-label {
    padding-inline: var(--inset);
  }
  .field-cell select {
    font-weight: 500;
    font-size: 0.89rem;
  }
  .amount input,
  .subtotal .value {
    font-size: 1.22rem;
    letter-spacing: -0.02em;
    padding-block: 2px;
  }
  .amount input {
    font-weight: 550;
    padding-inline: var(--inset);
    font-variant-numeric: tabular-nums;
  }
  .unitpick {
    position: relative;
  }
  .unitpick select {
    position: absolute;
    inset: 0;
    opacity: 0;
    cursor: pointer;
    width: 100%;
    height: 100%;
    font-size: 1rem;
  }
  .chosen {
    display: flex;
    gap: 6px;
    align-items: center;
    justify-content: space-between;
    padding: 5px 5px 5px var(--inset);
    min-height: 40px;
    color: var(--mod-text);
    font-size: 0.89rem;
    font-weight: 500;
    line-height: 1.3;
  }
  .chosen :global(svg) {
    width: 15px;
    height: 15px;
    stroke-width: 2;
  }
  .subtotal {
    background: var(--mod-accent-wash);
    text-align: right;
  }
  .subtotal .value {
    display: grid;
    align-items: center;
    min-height: var(--control-height);
    padding-inline: var(--inset);
    line-height: 1.25;
    color: var(--mod-accent-text);
  }
  .value {
    font-size: 0.96rem;
    font-weight: 720;
    letter-spacing: -0.012em;
    min-width: 0;
  }
  .value .symbol {
    font-weight: 500;
    letter-spacing: 0;
    white-space: nowrap;
    font-size: 0.88em;
    color: var(--mod-muted);
  }
  .row.pinned .symbol {
    color: var(--mod-accent-text);
  }
  .tools {
    display: grid;
    background: var(--mod-border);
    gap: 1px;
    grid-template-columns: minmax(0, 1fr) 175px auto;
  }
  .tools select,
  .only {
    background: var(--mod-card);
    border: 0;
    font-size: 0.8rem;
  }
  .tools select {
    padding-left: var(--inset);
    padding-right: 8px;
  }
  .only {
    color: var(--mod-muted);
    font-weight: 550;
    padding-inline: 16px;
    gap: 6px;
  }
  .only[aria-pressed='true'] {
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .tools select:focus-visible {
    outline-offset: -2px;
  }
  .headings,
  .row {
    display: grid;
    grid-template-columns: var(--columns);
    align-items: stretch;
  }
  .headings {
    font-size: 0.75rem;
    font-weight: 600;
    background: var(--mod-card-2);
    color: var(--mod-muted);
    min-height: 35px;
    align-items: center;
  }
  .headings span:first-child {
    padding-left: var(--inset);
  }
  .headings span:last-child {
    text-align: right;
    padding-right: var(--action);
  }
  .row {
    border-bottom: 1px solid var(--mod-border);
  }
  .results {
    overflow-anchor: none;
  }
  @media (height > 530px) {
    .results button {
      scroll-margin-top: var(--header-height);
    }
  }
  .row:last-child {
    border-bottom: 0;
  }
  .row:hover {
    background: var(--mod-card-2);
  }
  .identity,
  .system {
    display: flex;
    align-items: center;
  }
  .row .identity {
    justify-content: flex-start;
    text-align: left;
    gap: 10px;
    font-weight: 600;
    padding-right: 6px;
    min-width: 0;
  }
  .identity small {
    display: none;
  }
  .tile {
    display: grid;
    place-items: center;
    align-self: stretch;
    min-height: 44px;
    width: 50px;
    flex: none;
    color: var(--mod-muted);
    background: var(--mod-card-2);
    font-size: 0.88rem;
    font-weight: 650;
    text-align: center;
  }
  .tile.small {
    font-size: 0.72rem;
    line-height: 1.12;
    padding-inline: 3px;
  }
  .system,
  .identity small {
    font-size: 0.75rem;
    font-weight: 400;
    color: var(--mod-muted);
  }
  .row button {
    min-width: 0;
    border: 0;
    background: transparent;
    white-space: normal;
    gap: 0;
    padding: 0;
  }
  .row button:enabled:hover {
    background: var(--mod-accent-faint);
  }
  .pin,
  .copy {
    display: grid;
    align-items: center;
    justify-items: center;
    min-height: 44px;
  }
  .pin {
    width: var(--action);
  }
  .copy {
    grid-template-columns: minmax(0, 1fr) var(--action);
    text-align: right;
  }
  .copy .value {
    justify-self: end;
    padding-block: 6px;
  }
  .copy:disabled {
    opacity: 1;
  }
  .copy:disabled :global(svg) {
    opacity: 0.28;
  }
  .copy :global(svg),
  .pin :global(svg),
  .only :global(svg) {
    height: 16px;
    width: 16px;
    color: var(--mod-muted);
  }
  .pin[aria-pressed='true'] :global(svg),
  .only[aria-pressed='true'] :global(svg) {
    fill: var(--mod-accent);
    color: var(--mod-accent-text);
  }
  .row.pinned {
    background: var(--mod-accent-wash);
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  .pinned .tile {
    background: var(--mod-accent-surface);
  }
  .pinned .identity,
  .pinned .tile,
  .pinned .value,
  button:enabled:hover :global(svg) {
    color: var(--mod-accent-text);
  }
  .copy.copied :global(svg) {
    color: var(--mod-positive);
  }
  .empty {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 12px;
    background: var(--mod-card);
    padding: 20px 0;
    color: var(--mod-muted);
  }
  @container (max-width:565px) {
    .top,
    .results {
      --inset: 11px;
      --columns: minmax(0, 0.94fr) minmax(0, 1fr) var(--action);
    }
    .inputs {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .system {
      display: none;
    }
    .identity small {
      display: block;
      font-size: 0.68rem;
    }
    .tools {
      grid-template-columns: minmax(0, 1fr) 120px var(--action);
    }
    .only {
      padding: 0;
    }
    .only span {
      display: none;
    }
    .tools select,
    .field-cell select,
    .chosen {
      font-size: 0.79rem;
    }
    .chosen {
      gap: 4px;
    }
    .row .identity {
      font-size: 0.77rem;
      gap: 8px;
      padding-block: 0;
    }
    .identity > span:last-child {
      padding-block: 6px;
    }
    .tile {
      font-size: 0.78rem;
    }
    .tile.small {
      font-size: 0.65rem;
    }
    .headings span:last-child {
      padding-right: var(--action);
      white-space: nowrap;
    }
    .copy .value {
      font-size: 0.85rem;
    }
  }
  @container (max-width:420px) {
    .headings,
    .tile {
      display: none;
    }
    .row {
      grid-template-columns: minmax(0, 1fr) var(--action);
    }
    .row button {
      min-height: var(--action);
    }
    .row .identity,
    .copy .value {
      padding-inline-start: var(--inset);
    }
    .identity > span:last-child {
      display: flex;
      align-items: baseline;
      flex-wrap: wrap;
      column-gap: 7px;
    }
    .pin {
      grid-area: 1 / 2;
    }
    .copy {
      grid-column: 1 / -1;
      text-align: left;
    }
    .copy .value {
      justify-self: start;
    }
    .tools select {
      padding-inline-start: 7px;
    }
  }
  @container (max-width:360px) {
    .digits {
      max-width: 92px;
      padding-inline: 4px;
      margin-right: 1px;
      font-size: 0.7rem;
    }
    .top,
    .results {
      --action: 40px;
    }
    .tools {
      grid-template-columns: minmax(0, 1fr) 108px var(--action);
    }
    .field-cell select {
      font-size: 0.79rem;
    }
    .tools :global(input::placeholder) {
      font-size: 0.75rem;
    }
    .amount input,
    .subtotal .value {
      font-size: 1.03rem;
    }
  }
  @media (max-height: 530px) {
    .top {
      position: static;
    }
  }
</style>
