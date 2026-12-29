<script lang="ts">
  import { getAbortSignal, onDestroy, tick, untrack } from 'svelte';
  import CalculatorDialog, { calculatorDebounceMs } from '../CalculatorDialog.svelte';
  import EdgeLatch from '../EdgeLatch.svelte';
  import Icon from '../Icon.svelte';
  import {
    ApiError,
    api,
    readSignal,
    requireData,
    validatedData,
    type ValidationIssue,
  } from '../api';
  import { pause } from '../async';
  import { comparisonPins } from '../comparison-pins.svelte';
  import type { SettingsSaved } from '../user-settings';
  import CountryTable from './CountryTable.svelte';
  import DrinkRow from './DrinkRow.svelte';
  import DrinkSummary from './DrinkSummary.svelte';
  import {
    drinkRequest,
    gramLabel,
    isExpressionField,
    newDrink,
    rangeLabel,
    type Calculation,
    type Configuration,
    type ExpressionField,
  } from './model';
  import {
    emptyEditor,
    loadEditor,
    remembersDrinks,
    saveEditor,
    storageKey,
    type Editor,
    type SaveAction,
  } from './preferences';

  let {
    accountId,
    onclose,
    onSettingsSaved,
  }: {
    accountId: string;
    onclose: () => void;
    onSettingsSaved?: SettingsSaved;
  } = $props();
  let config = $state.raw<Configuration>();
  let editor = $state<Editor>();
  let calculation = $state.raw<Calculation>();
  let lengthIssue = $state.raw<ValidationIssue>();
  let failure = $state.raw<unknown>();
  let storageWarning = $state('');
  let retry = $state(0);
  let resets = $state(0);
  let rows = $state<HTMLDivElement>();
  const request = $derived.by(() => {
    const current = editor;
    if (!current) return;
    // Every response includes all countries. Changing the total only selects an equivalent.
    const unit = untrack(() => current.displayUnit);
    return drinkRequest(unit, current.drafts, current.finalVolume);
  });

  const pins = comparisonPins('pinned_drink_units', {
    profile: () => config?.profile,
    reload: async () => {
      config = await configuration();
    },
    saved: () => onSettingsSaved,
  });
  const definitions = $derived(config?.definitions.filter((d) => d.is_convertible) ?? []);
  const result = $derived(lengthIssue ? undefined : calculation);
  const amounts = $derived(new Map(result?.equivalents.map(({ unit, amount }) => [unit, amount])));
  const issues = $derived.by(() => {
    const rowIssues = new Map<number, Map<ExpressionField, string>>();
    let volumeIssue: string | undefined;
    const errors = lengthIssue ? [lengthIssue] : failure instanceof ApiError ? failure.issues : [];
    for (const { path, message } of errors) {
      const [, key, index] = path;
      const field = path.at(-1);
      if (key === 'final_volume_millilitres') {
        volumeIssue = message;
      } else if (
        key === 'rows' &&
        typeof index === 'number' &&
        isExpressionField(editor?.drafts[index], field)
      ) {
        const row = rowIssues.get(index) ?? new Map<ExpressionField, string>();
        row.set(field, message);
        rowIssues.set(index, row);
      } else return undefined;
    }
    return errors.length ? { rowIssues, volumeIssue } : undefined;
  });

  async function configuration(signal?: AbortSignal) {
    return requireData(
      await api.GET('/api/standard-drinks/config', { signal: readSignal(signal) }),
    );
  }

  function reset() {
    if (!config || !editor) return;
    pins.cancel();
    editor = emptyEditor(config.default_unit, editor.lastKind, editor.remember);
    lengthIssue = undefined;
    storageWarning = '';
    resets++;
    rows?.scrollIntoView({ block: 'start' });
  }

  async function focusRow(index: number) {
    await tick();
    rows?.children[index]?.querySelector<HTMLInputElement>('input:not([type="checkbox"])')?.focus();
  }

  function addDrink() {
    if (!config || !editor || editor.drafts.length >= config.max_rows) return;
    editor.drafts.push(newDrink(config.default_unit, editor.lastKind));
    void focusRow(editor.drafts.length - 1);
  }

  function removeDrink(index: number) {
    if (!editor) return;
    editor.drafts.splice(index, 1);
    void focusRow(Math.min(index, editor.drafts.length - 1));
  }

  // AppShell remounts the dialog when the account changes. Flush to the original owner.
  const owner = untrack(() => accountId);
  let pendingSave: ReturnType<typeof setTimeout> | undefined;
  let previousRemember: boolean | undefined;

  function persist(action: SaveAction) {
    if (!editor) return;
    try {
      if (saveEditor(owner, editor, action)) {
        storageWarning = '';
      } else {
        editor.remember = false;
        storageWarning =
          'Another tab changed Remember drinks. Reopen this dialog to load the saved entries.';
      }
    } catch {
      if (action === 'toggle') editor.remember = !editor.remember;
      storageWarning = 'Cannot update saved drinks on this device.';
    }
  }

  function setRemember(remember: boolean) {
    if (!editor || editor.remember === remember) return;
    editor.remember = remember;
    persist('toggle');
  }

  function flushSave() {
    if (pendingSave === undefined) return;
    clearTimeout(pendingSave);
    pendingSave = undefined;
    persist('edit');
  }
  onDestroy(flushSave);

  function storageChanged(event: StorageEvent) {
    if (!editor?.remember || (event.key !== null && event.key !== storageKey(owner))) return;
    try {
      if (remembersDrinks(owner)) return;
    } catch {
      storageWarning = 'Cannot read saved drinks on this device.';
    }
    editor.remember = false;
  }

  $effect(() => {
    if (!editor) return;
    // Track the preferences on every edit and the entries only while opted in.
    editor.lastKind;
    editor.displayUnit;
    if (editor.remember) request;
    clearTimeout(pendingSave);
    // Opening a dialog and receiving a storage event must never write back.
    pendingSave =
      previousRemember === editor.remember
        ? setTimeout(flushSave, calculatorDebounceMs)
        : undefined;
    previousRemember = editor.remember;
  });

  $effect(() => {
    retry;
    const signal = getAbortSignal();
    const body = request;
    failure = undefined;
    calculation = undefined;
    lengthIssue = undefined;

    async function load() {
      try {
        if (!body) {
          const data = await configuration(signal);
          if (signal.aborted) return;
          config = data;
          try {
            editor = loadEditor(owner, data);
          } catch {
            storageWarning = 'Could not restore saved drinks on this device.';
            editor = emptyEditor(data.default_unit);
          }
          return;
        }
        await pause(calculatorDebounceMs, signal);
        if (signal.aborted) return;
        const data = validatedData(
          await api.POST('/api/standard-drinks/calculate', {
            body,
            signal: readSignal(signal),
          }),
        );
        if (!signal.aborted) calculation = data;
      } catch (error) {
        if (!signal.aborted) failure = error;
      }
    }
    void load();
  });
</script>

<svelte:window onstorage={storageChanged} onpagehide={flushSave} />

{#snippet units(showGrams = false)}
  {#each definitions as item (item.unit)}
    <option value={item.unit}
      >{item.country_name}{showGrams ? ' · ' + gramLabel(item) + ' g' : ''}</option
    >
  {/each}
{/snippet}

{#snippet remember()}
  {#if editor}
    <EdgeLatch
      name="remember-drinks"
      label="Remember drinks"
      hint="Save drinks in this browser. Turn this off to delete the saved entries."
      bind:checked={() => editor!.remember, setRemember}
    />
  {/if}
{/snippet}

<CalculatorDialog
  title="Standard drinks"
  icon="local_bar"
  {onclose}
  busy={pins.busy}
  reset={config && reset}
  failure={pins.failure ?? (issues ? undefined : failure)}
  retry={pins.failure
    ? pins.reload
    : () => {
        retry++;
      }}
  retryLabel={pins.failure ? 'Reload pins' : 'Retry'}
>
  {#snippet status()}
    {#if editor}<div class="remember header">{@render remember()}</div>{/if}
  {/snippet}
  {#if config && editor}
    <div class="calculator">
      {#if storageWarning}<div class="notice" role="alert">{storageWarning}</div>{/if}
      <div bind:this={rows}>
        {#each editor.drafts as draft, index (draft)}
          <DrinkRow
            bind:draft={editor.drafts[index]!}
            {index}
            {units}
            grams={rangeLabel(result?.rows[index]?.pure_alcohol_grams)}
            maxLength={config.max_expression_length}
            fields={issues?.rowIssues.get(index)}
            onLengthIssue={(issue) => (lengthIssue = issue)}
            onKind={(kind) => {
              if (editor) editor.lastKind = kind;
            }}
            remove={editor.drafts.length > 1 ? () => removeDrink(index) : undefined}
          />
        {/each}
      </div>
      <div class="add-row">
        <button class="add" disabled={editor.drafts.length >= config.max_rows} onclick={addDrink}>
          <Icon name="plus" />Add drink
        </button>
        <div class="remember narrow">{@render remember()}</div>
      </div>
      <DrinkSummary
        bind:displayUnit={editor.displayUnit}
        bind:finalVolume={editor.finalVolume}
        {units}
        volume={calculation?.final_volume_millilitres}
        {result}
        total={amounts.get(editor.displayUnit)}
        maxLength={config.max_expression_length}
        pending={!result && !failure && !lengthIssue}
        issue={issues?.volumeIssue}
        onLengthIssue={(message) =>
          (lengthIssue = message
            ? { path: ['body', 'final_volume_millilitres'], message }
            : undefined)}
      />
      {#key resets}
        <CountryTable {config} unit={editor.displayUnit} {amounts} {pins} />
      {/key}
    </div>
  {:else if !failure}
    <div class="notice" role="status"><Icon name="spinner" spin />Loading definitions…</div>
  {/if}
</CalculatorDialog>

<style>
  .calculator {
    container-type: inline-size;
    font-variant-numeric: tabular-nums;
  }
  .notice {
    display: flex;
    gap: 12px;
    align-items: center;
    padding: 12px;
  }
  .notice[role='alert'] {
    color: var(--mod-warning-text);
  }
  .add-row {
    display: flex;
    border-bottom: 1px solid var(--mod-border);
  }
  .add {
    flex: 1;
    min-height: 44px;
    border: 0;
    background: var(--mod-card);
    color: var(--mod-accent-text);
    --focus-outline-offset: -2px;
  }
  .remember {
    width: 166px;
    display: grid;
    --latch-divider: 0 0 0 1px;
    --latch-font-size: 0.75rem;
  }
  .narrow {
    display: none;
  }
  @container modal (max-width:540px) {
    .header {
      display: none;
    }
    .narrow {
      display: grid;
      width: min(52%, 166px);
    }
  }
</style>
