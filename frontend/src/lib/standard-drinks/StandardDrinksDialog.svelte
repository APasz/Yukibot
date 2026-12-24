<script lang="ts">
  import { getAbortSignal, tick } from 'svelte';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import {
    ApiError,
    api,
    errorMessage,
    readSignal,
    requireData,
    sessionExpired,
    validatedData,
    type ValidationIssue,
  } from '../api';
  import { pause } from '../async';
  import { signInHref } from '../signin';
  import CountryTable from './CountryTable.svelte';
  import DrinkRow from './DrinkRow.svelte';
  import {
    drinkRequest,
    gramLabel,
    newDrink,
    rangeLabel,
    rowColour,
    type Calculation,
    type Configuration,
    type Draft,
  } from './model';

  let { onclose }: { onclose: () => void } = $props();
  let config = $state.raw<Configuration>();
  let drafts = $state<Draft[]>([]);
  let displayUnit = $state('');
  let result = $state.raw<Calculation>();
  let failure = $state.raw<unknown>();
  let retry = $state(0);
  let resets = $state(0);
  let editor = $state<HTMLDivElement>();

  const definitions = $derived(
    config?.definitions
      .filter((item) => item.is_convertible)
      .map((item) => ({
        unit: item.unit,
        label: item.country_name + ' · ' + gramLabel(item) + ' g',
      })) ?? [],
  );
  const amounts = $derived(new Map(result?.equivalents.map(({ unit, amount }) => [unit, amount])));
  const total = $derived(amounts.get(displayUnit));
  const totalLabel = $derived(rangeLabel(total));
  const exactGrams = $derived(
    result && result.pure_alcohol_grams.minimum === result.pure_alcohol_grams.maximum
      ? Number(result.pure_alcohol_grams.minimum)
      : 0,
  );
  const rowIssues = $derived.by(() => {
    const issues = new Map<number, ValidationIssue[]>();
    if (failure instanceof ApiError) {
      for (const issue of failure.issues) {
        const [, key, index] = issue.path;
        if (key !== 'rows' || typeof index !== 'number') continue;
        const row = issues.get(index) ?? [];
        row.push(issue);
        issues.set(index, row);
      }
    }
    return issues;
  });

  function reset(configuration: Configuration) {
    displayUnit = configuration.default_unit;
    drafts = [newDrink(displayUnit)];
    resets++;
    editor?.scrollIntoView({ block: 'start' });
  }

  async function focusRow(index: number) {
    await tick();
    editor?.children[index]?.querySelector('select')?.focus();
  }

  function addDrink() {
    if (!config || drafts.length >= config.max_rows) return;
    drafts.push(newDrink(config.default_unit));
    void focusRow(drafts.length - 1);
  }

  function removeDrink(index: number) {
    drafts.splice(index, 1);
    void focusRow(Math.min(index, drafts.length - 1));
  }

  $effect(() => {
    retry;
    const signal = getAbortSignal();
    const body = config && drinkRequest(displayUnit, drafts);
    failure = undefined;
    result = undefined;

    async function load() {
      try {
        if (!body) {
          const data = requireData(
            await api.GET('/api/standard-drinks/config', { signal: readSignal(signal) }),
          );
          if (signal.aborted) return;
          config = data;
          reset(data);
          return;
        }
        await pause(150, signal);
        if (signal.aborted) return;
        const data = validatedData(
          await api.POST('/api/standard-drinks/calculate', {
            body,
            signal: readSignal(signal),
          }),
          {},
        );
        if (!signal.aborted) result = data;
      } catch (error) {
        if (!signal.aborted) failure = error;
      }
    }
    void load();
  });
</script>

{#snippet units()}
  {#each definitions as item (item.unit)}
    <option value={item.unit}>{item.label}</option>
  {/each}
{/snippet}

<Dialog title="Standard drinks" expandable flush outsideScrollbar closeOnBackdrop {onclose}>
  {#snippet headerStart()}
    <span class="drink-icon"><Icon name="local_bar" /></span>
  {/snippet}
  {#snippet headerActions()}
    <button disabled={!config} aria-label="Reset" onclick={() => config && reset(config)}>
      <Icon name="undo" /><span class="reset-label">Reset</span>
    </button>
  {/snippet}
  {#if failure && !rowIssues.size}
    <div class="notice error" role="alert">
      <span>{errorMessage(failure)}</span>
      {#if sessionExpired(failure)}
        <a href={signInHref(location.pathname + location.search)} target="_blank" rel="noopener"
          >Sign in</a
        >
      {/if}
      <button onclick={() => retry++}>Retry</button>
    </div>
  {/if}
  {#if config}
    <div class="calculator">
      <div class="input-summary">
        <div class="editor" bind:this={editor}>
          {#each drafts as draft, index (draft)}
            <DrinkRow
              bind:draft={drafts[index]!}
              {index}
              {units}
              maxLength={config.max_expression_length}
              issues={rowIssues.get(index) ?? []}
              remove={drafts.length > 1 ? () => removeDrink(index) : undefined}
            />
          {/each}
          <button class="add" disabled={drafts.length >= config.max_rows} onclick={addDrink}>
            <Icon name="plus" />Add drink
          </button>
        </div>
        <section aria-label="Drink breakdown">
          <label class="field-cell">
            <span class="field-label">Standard drinks in</span>
            <select bind:value={displayUnit}>{@render units()}</select>
          </label>
          <div class="total" aria-live="polite" aria-busy={!result && !failure}>
            <strong>{totalLabel} {displayUnit} {totalLabel === '1' ? 'drink' : 'drinks'}</strong>
            <span>{rangeLabel(result?.pure_alcohol_grams)} g pure alcohol</span>
          </div>
          <div class="bar" aria-hidden="true">
            {#if exactGrams > 0 && result}
              {#each result.rows as row, i}
                <span
                  style:background={rowColour(i)}
                  style:flex-grow={Number(row.pure_alcohol_grams.minimum) / exactGrams}
                ></span>
              {/each}
            {/if}
          </div>
          <ol>
            {#each drafts as draft, i (draft)}
              {@const row = result?.rows[i]}
              <li>
                <span class="key" style:background={rowColour(i)}></span>
                <span>Drink {i + 1}</span>
                <span class="grams">{rangeLabel(row?.pure_alcohol_grams)} g</span>
                <strong>{rangeLabel(row?.amount)}</strong>
              </li>
            {/each}
          </ol>
        </section>
      </div>
      {#key resets}
        <CountryTable {config} unit={displayUnit} {amounts} />
      {/key}
    </div>
  {:else if !failure}
    <div class="notice" role="status"><Icon name="spinner" spin />Loading definitions…</div>
  {/if}
</Dialog>

<style>
  .drink-icon {
    display: grid;
    align-items: center;
    color: var(--mod-accent-text);
    padding-left: var(--panel-padding);
    margin-right: -6px;
  }
  .drink-icon :global(svg) {
    width: 20px;
    height: 20px;
  }
  .notice {
    display: flex;
    gap: 12px;
    align-items: center;
    padding: 12px;
  }
  .notice span {
    flex: 1;
  }
  .calculator {
    container-type: inline-size;
    font-variant-numeric: tabular-nums;
  }
  .input-summary {
    display: grid;
    grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  }
  .editor {
    border-right: 1px solid var(--mod-border);
  }
  .add {
    width: 100%;
    min-height: 44px;
    border: 0;
    background: var(--mod-card);
    color: var(--mod-accent-text);
  }
  section {
    position: sticky;
    top: 0;
    align-self: start;
  }
  section .field-cell {
    border-bottom: 1px solid var(--mod-border);
  }
  select {
    font-weight: 500;
  }
  .total {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    justify-content: space-between;
    padding: 8px 12px;
    gap: 0 8px;
    background: var(--mod-accent-wash);
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .total strong {
    font-size: 1.22rem;
    color: var(--mod-accent-text);
  }
  .bar {
    display: flex;
    height: 5px;
    background: var(--mod-border);
  }
  ol {
    margin: 0;
    padding: 6px 12px;
    list-style: none;
    font-size: 0.78rem;
  }
  li {
    display: grid;
    grid-template-columns: 7px 1fr 1.35fr 1fr;
    gap: 8px;
    padding: 3px 0;
    align-items: center;
  }
  .key {
    height: 7px;
  }
  .grams {
    color: var(--mod-muted);
  }
  .grams,
  li strong {
    text-align: right;
  }
  @container (max-width: 555px) {
    .input-summary {
      grid-template-columns: minmax(0, 1fr);
    }
    .editor {
      border: 0;
      border-bottom: 1px solid var(--mod-border);
    }
  }
  @container (max-width: 330px) {
    .total strong {
      font-size: 1.08rem;
    }
    .total {
      padding-inline: 10px;
    }
  }
  @media (max-width: 405px) {
    .reset-label,
    .drink-icon {
      display: none;
    }
  }
</style>
