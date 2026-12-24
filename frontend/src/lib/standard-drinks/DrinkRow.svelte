<script lang="ts">
  import type { Snippet } from 'svelte';
  import { expressionInput } from '../CalculatorDialog.svelte';
  import Icon from '../Icon.svelte';
  import type { ValidationIssue } from '../api';
  import { rowColour, type Draft } from './model';

  let {
    draft = $bindable(),
    index,
    units,
    maxLength,
    issues,
    onLengthIssue,
    remove,
  }: {
    draft: Draft;
    index: number;
    units: Snippet;
    maxLength: number;
    issues: readonly ValidationIssue[];
    onLengthIssue: (issue?: ValidationIssue) => void;
    remove?: () => void;
  } = $props();
  const id = $props.id();
  const name = $derived('Drink ' + (index + 1));
  const fields = $derived(issues.map(({ path }) => path.at(-1)));

  function expression(field: 'volume_millilitres' | 'alcohol_by_volume_percent' | 'amount') {
    return {
      ...expressionInput(maxLength, (message) =>
        onLengthIssue(message ? { path: ['body', 'rows', index, field], message } : undefined),
      ),
      inputmode: 'decimal',
      title: 'Enter a number, or use + and × to add and multiply.',
      onfocus: selectZero,
      'aria-invalid': fields.includes(field),
    } as const;
  }

  function selectZero(event: FocusEvent & { currentTarget: HTMLInputElement }) {
    if (event.currentTarget.value === '0') event.currentTarget.select();
  }
</script>

<div
  class="field-grid"
  role="group"
  aria-label={name}
  aria-describedby={issues.length ? id : undefined}
>
  <span class="index" style:border-color={rowColour(index)}>{index + 1}</span>
  <label class="field-cell kind">
    <select aria-label={name + ' type'} bind:value={draft.kind}>
      <option value="beverage">Beverage</option>
      <option value="standard_drinks">Standard drinks</option>
    </select>
  </label>
  <button disabled={!remove} onclick={remove} aria-label={'Remove drink ' + (index + 1)}>
    <Icon name="trash" />
  </button>
  <div class="field-grid field-cell-wide" class:count={draft.kind === 'standard_drinks'}>
    {#if draft.kind === 'beverage'}
      <label class="field-cell">
        <span class="field-label">Volume (mL)</span>
        <input
          {...expression('volume_millilitres')}
          bind:value={draft.beverage.volume_millilitres}
        />
      </label>
      <label class="field-cell">
        <span class="field-label">ABV (%)</span>
        <input
          {...expression('alcohol_by_volume_percent')}
          bind:value={draft.beverage.alcohol_by_volume_percent}
        />
      </label>
    {:else}
      <label class="field-cell">
        <span class="field-label">Amount</span>
        <input {...expression('amount')} bind:value={draft.standard_drinks.amount} />
      </label>
      <label class="field-cell">
        <span class="field-label">Definition</span>
        <select bind:value={draft.standard_drinks.from_unit}>
          {@render units()}
        </select>
      </label>
    {/if}
  </div>
  {#if issues.length}
    <div class="field-cell-wide error" {id} role="alert">
      {issues.map(({ message }) => message).join(' ')}
    </div>
  {/if}
</div>

<style>
  .field-grid[role='group'] {
    grid-template-columns: 40px minmax(0, 1fr) 44px;
    border-bottom: 1px solid var(--mod-border);
  }
  .field-grid.field-cell-wide {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .field-grid.count {
    grid-template-columns: minmax(80px, 1fr) minmax(0, 2.35fr);
  }
  @container (max-width: 330px) {
    .count select {
      font-size: 0.78rem;
      padding-left: 8px;
    }
  }
  .index {
    display: grid;
    place-items: center;
    border-left: 3px solid;
    font-size: 0.8rem;
    font-weight: 700;
  }
  .kind,
  .index,
  button {
    background: var(--mod-card-2);
  }
  .index,
  button {
    color: var(--mod-muted);
  }
  .kind select {
    font-weight: 700;
  }
  input,
  select {
    font-weight: 500;
  }
  button {
    border: 0;
  }
  button:hover:enabled {
    background: var(--mod-negative-surface);
    color: var(--mod-negative-text);
  }
  .error {
    padding: 6px 12px;
    background: var(--mod-negative-surface);
    color: var(--mod-negative-text);
    font-size: 0.78rem;
  }
  input[aria-invalid='true'] {
    box-shadow: inset 0 -2px var(--mod-negative);
  }
</style>
