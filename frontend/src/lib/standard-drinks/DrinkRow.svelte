<script lang="ts">
  import type { Snippet } from 'svelte';
  import { expressionInput } from '../CalculatorDialog.svelte';
  import EdgeLatch from '../EdgeLatch.svelte';
  import FieldError from '../FieldError.svelte';
  import Icon from '../Icon.svelte';
  import type { ValidationIssue } from '../api';
  import { rowColour, type Draft, type ExpressionField } from './model';

  let {
    draft = $bindable(),
    index,
    units,
    grams,
    onKind,
    maxLength,
    fields,
    onLengthIssue,
    remove,
  }: {
    draft: Draft;
    index: number;
    units: Snippet;
    grams: string;
    onKind: (kind: Draft['kind']) => void;
    maxLength: number;
    fields?: ReadonlyMap<ExpressionField, string>;
    onLengthIssue: (issue?: ValidationIssue) => void;
    remove?: () => void;
  } = $props();
  const id = $props.id();
  const name = $derived('Drink ' + (index + 1));

  function expression(field: ExpressionField) {
    return {
      ...expressionInput(maxLength, (message) =>
        onLengthIssue(message ? { path: ['body', 'rows', index, field], message } : undefined),
      ),
      inputmode: 'decimal',
      'data-tooltip': 'Use + to add or × to multiply.',
      onfocus: selectZero,
      'aria-invalid': fields?.has(field),
      'aria-describedby': fields?.has(field) ? id + '-' + field : undefined,
    } as const;
  }

  function selectZero(event: FocusEvent & { currentTarget: HTMLInputElement }) {
    if (event.currentTarget.value === '0') event.currentTarget.select();
  }
</script>

<div class="field-grid validated-fields" role="group" aria-label={name}>
  <span class="index" style:border-color={rowColour(index)}>{index + 1}</span>
  <div class="kind">
    <EdgeLatch
      name={id + '-method'}
      label="Standard drinks"
      checkedLabel="Volume & ABV"
      ariaLabel={'Use volume and ABV for drink ' + (index + 1)}
      hint={draft.kind === 'beverage' ? 'Use standard drinks' : 'Use volume and ABV'}
      bind:checked={
        () => draft.kind === 'beverage',
        (enabled) => {
          draft.kind = enabled ? 'beverage' : 'standard_drinks';
          onKind(draft.kind);
        }
      }
    />
  </div>
  <div
    class="field-grid inputs"
    class:count={draft.kind === 'standard_drinks'}
    oninput={() => onKind(draft.kind)}
  >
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
        <span class="field-label">Count</span>
        <input {...expression('amount')} bind:value={draft.standard_drinks.amount} />
      </label>
      <label class="field-cell">
        <span class="field-label">Country</span>
        <select bind:value={draft.standard_drinks.from_unit}>
          {@render units()}
        </select>
      </label>
    {/if}
  </div>
  <div class="field-cell alcohol">
    <span class="field-label">Alcohol</span>
    <strong>{grams} g</strong>
  </div>
  <button disabled={!remove} onclick={remove} aria-label={'Remove drink ' + (index + 1)}>
    <Icon name="trash" />
  </button>
  {#each fields as [field, message] (field)}
    <FieldError id={id + '-' + field} {message} />
  {/each}
</div>

<style>
  .field-grid[role='group'] {
    grid-template-columns: 34px minmax(166px, 1.3fr) minmax(0, 2fr) minmax(95px, 0.86fr) 44px;
    border-bottom: 1px solid var(--mod-border);
  }
  .index {
    display: grid;
    place-items: center;
    border-left: 3px solid;
    font-size: 0.8rem;
    font-weight: 700;
    color: var(--mod-muted);
    background: var(--mod-card);
  }
  .kind {
    display: grid;
    min-width: 0;
    --latch-divider: 0;
    font-size: 0.8rem;
  }
  .inputs {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .inputs.count {
    grid-template-columns: minmax(68px, 0.8fr) minmax(0, 1.55fr);
  }
  input,
  select {
    font-size: 1rem;
    font-weight: 500;
  }
  select {
    font-size: 0.875rem;
  }
  .alcohol strong {
    font-weight: 600;
    color: var(--mod-text);
    font-size: 0.94rem;
    padding: 8px 12px;
    overflow-wrap: anywhere;
  }
  button {
    padding: 0;
    border: 0;
    background: var(--mod-card);
    color: var(--mod-muted);
    --focus-outline-offset: -2px;
  }
  button:hover:enabled {
    background: var(--mod-negative-surface);
    color: var(--mod-negative-text);
  }
  @container (max-width: 590px) {
    .field-grid[role='group'] {
      grid-template-columns: 32px minmax(0, 1fr) 42px 44px;
    }
    .kind {
      grid-column: 2/4;
      --latch-grip: 26px;
    }
    button {
      grid-column: 4;
      grid-row: 1;
    }
    .inputs {
      grid-column: 1/3;
    }
    .alcohol {
      grid-column: 3/5;
    }
  }
  @container (max-width: 390px) {
    .field-grid[role='group'] {
      grid-template-columns: 29px minmax(0, 1fr) 30px 44px;
    }
    .inputs.count {
      grid-template-columns: minmax(52px, 0.7fr) minmax(0, 1.6fr);
    }
    .field-cell > :is(.field-label, input, select, strong) {
      padding-inline: 7px;
    }
    select {
      font-size: 0.78rem;
    }
    .alcohol strong {
      font-size: 0.85rem;
    }
  }
</style>
