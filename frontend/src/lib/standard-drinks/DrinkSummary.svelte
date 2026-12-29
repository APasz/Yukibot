<script lang="ts">
  import type { Snippet } from 'svelte';
  import { expressionInput } from '../CalculatorDialog.svelte';
  import FieldError from '../FieldError.svelte';
  import Icon from '../Icon.svelte';
  import { rangeLabel, type Calculation } from './model';

  let {
    displayUnit = $bindable(),
    finalVolume = $bindable(),
    units,
    total,
    volume,
    result,
    pending,
    maxLength,
    issue,
    onLengthIssue,
  }: {
    displayUnit: string;
    finalVolume: string;
    units: Snippet<[boolean]>;
    total: Calculation['equivalents'][number]['amount'] | undefined;
    volume?: Calculation['final_volume_millilitres'];
    result?: Calculation;
    pending: boolean;
    maxLength: number;
    issue?: string;
    onLengthIssue: (message?: string) => void;
  } = $props();
  const id = $props.id();
  let volumeInput: HTMLInputElement;
  const totalLabel = $derived(rangeLabel(total));
  const abv = $derived(result?.mix_abv_percent);
  const override = $derived(finalVolume.trim() ? finalVolume : '');
  const automaticVolume = $derived(override ? undefined : volume);

  function clearVolume() {
    finalVolume = '';
    volumeInput.focus();
  }

  // Clearing an override can restore the sum after the input already has focus.
  $effect(() => {
    if (automaticVolume && document.activeElement === volumeInput) volumeInput.select();
  });
</script>

<section
  class="field-grid validated-fields"
  aria-label="Drink totals"
  aria-busy={pending}
  aria-live="polite"
>
  <label class="field-cell total">
    <span class="field-label">Total</span>
    <strong class:range={total && total.minimum !== total.maximum}>
      <span>{totalLabel} {displayUnit} {totalLabel === '1' ? 'drink' : 'drinks'}</span>
      <Icon name="chevron-down" />
    </strong>
    <select aria-label="Display total in" bind:value={displayUnit}>{@render units(true)}</select>
  </label>
  <div class="field-cell">
    <span class="field-label">Pure alcohol</span>
    <strong>{rangeLabel(result?.pure_alcohol_grams)} g</strong>
  </div>
  <div class="field-cell volume">
    <label class="field-label" for={id}>Final volume (mL)</label>
    <div class="control-group">
      <input
        {id}
        bind:this={volumeInput}
        {...expressionInput(maxLength, onLengthIssue)}
        bind:value={() => automaticVolume ?? override, (value) => (finalVolume = value)}
        onfocus={(event) => {
          if (automaticVolume) event.currentTarget.select();
        }}
        inputmode="decimal"
        placeholder="Optional"
        data-tooltip="Include mixers in the total. Clear this field to use the sum of the drink volumes."
        aria-invalid={!!issue}
        aria-describedby={issue ? id + '-error' : undefined}
      />
      {#if override}
        <button aria-label="Clear final volume" onclick={clearVolume}><Icon name="close" /></button>
      {:else}
        <Icon name="pencil" />
      {/if}
    </div>
    {#if issue}<FieldError id={id + '-error'} message={issue} />{/if}
  </div>
  <div class="field-cell">
    <span class="field-label">Mix ABV</span>
    <strong>{abv ? rangeLabel(abv) + '%' : '—'}</strong>
  </div>
</section>

<style>
  section {
    grid-template-columns: 1.3fr 0.96fr 1.15fr 0.93fr;
    --inset: 12px;
  }
  .field-cell {
    align-content: center;
    background: var(--mod-card-2);
  }
  .field-cell .field-label {
    padding-inline: var(--inset);
  }
  strong {
    font-size: 1.08rem;
    font-weight: 650;
    color: var(--mod-text);
    padding: 5px var(--inset) 10px;
    overflow-wrap: anywhere;
  }
  .field-cell.total {
    position: relative;
    background: var(--mod-accent-wash);
  }
  .total strong {
    display: flex;
    align-items: center;
    gap: 5px;
    color: var(--mod-accent-text);
    font-size: 1.2rem;
    font-weight: 700;
    letter-spacing: -0.02em;
  }
  .total strong.range {
    font-size: 1rem;
  }
  .total :global(svg) {
    flex: none;
  }
  .total select {
    position: absolute;
    inset: 0;
    height: 100%;
    opacity: 0;
    cursor: pointer;
  }
  .field-cell.volume {
    background: var(--mod-card);
  }
  .control-group {
    align-items: center;
  }
  .control-group input {
    font-size: 1rem;
    font-weight: 600;
    padding-inline: var(--inset) 0;
  }
  input:placeholder-shown::placeholder {
    color: var(--mod-muted);
  }
  .control-group button {
    border: 0;
    background: transparent;
    color: var(--mod-muted);
    padding: 0;
    width: 36px;
    --focus-outline-offset: -2px;
  }
  .control-group > :global(svg) {
    margin-inline: 6px var(--inset);
  }
  section :global(svg) {
    width: 14px;
    height: 14px;
    vertical-align: middle;
  }
  @container (max-width:590px) {
    section {
      grid-template-columns: 1.16fr 1fr;
      --inset: 9px;
    }
    .total strong {
      font-size: 1.05rem;
    }
  }
  @container (max-width:360px) {
    section {
      --inset: 7px;
    }
    strong {
      font-size: 0.92rem;
    }
    .total strong {
      font-size: 1rem;
    }
  }
</style>
