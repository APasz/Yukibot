<script lang="ts">
  import FieldError from '../../FieldError.svelte';
  import { readNumber, showNumber } from '../number-input';
  import type { Draft } from './draft.svelte';
  import { controlError, percent, sliderPosition, sliderValue, stepNumber } from './model';

  let { draft, id, field, label }: { draft: Draft; id: string; field: string; label: string } =
    $props();
  const errorId = $props.id();
  const row = $derived(draft.form.controls[id]!);
  const name = $derived([row.planet, row.label, label].filter(Boolean).join(' · '));
  const range = $derived(draft.form.control_ranges[field]!);
  const bounds = $derived(
    field === 'size' && !range.minimum ? { ...range, minimum: range.step } : range,
  );
  const disabled = $derived(!draft.enabled(id));
  const changed = $derived(draft.controls.get(id)?.values?.[field] !== undefined);
  const value = $derived(draft.value(id, field));
  const display = $derived(value ?? range.default ?? 1);
  const normal = $derived(percent(range.default ?? 1));
  const amount = $derived(value === null ? null : percent(value));
  const displayText = $derived((amount ?? normal) + '%');
  const position = $derived(sliderPosition(display, bounds));
  const error = $derived(changed ? controlError(field, value) : undefined);

  function slide(input: HTMLInputElement) {
    const next = sliderValue(input.valueAsNumber, bounds);
    if (next !== display) draft.setValue(id, field, next);
    // Snapping can leave the computed position unchanged, even when an exact value changed.
    input.valueAsNumber = position;
  }

  function adjust(event: KeyboardEvent & { currentTarget: HTMLInputElement }) {
    const slider = event.currentTarget.type === 'range';
    if (slider && (event.key === 'Home' || event.key === 'End')) {
      event.preventDefault();
      draft.setValue(id, field, event.key === 'Home' ? bounds.minimum : bounds.maximum);
      return;
    }
    const next = stepNumber(event, display, bounds, slider ? bounds.maximum : Infinity);
    if (next !== undefined) draft.setValue(id, field, next);
  }
</script>

<div class="slider" class:disabled class:changed>
  <span class="legend">{label}</span>
  <div class="rail" style:--position={position + '%'}>
    <input
      type="range"
      aria-label={name}
      aria-valuetext={error ?? displayText}
      min="0"
      max="100"
      step="0.1"
      value={position}
      {disabled}
      onkeydown={adjust}
      oninput={(e) => slide(e.currentTarget)}
    />
  </div>
  <label
    class="amount"
    class:invalid={!!error}
    data-tooltip={error ? undefined : displayText + ' · Clear to restore the game default'}
  >
    <input
      type="number"
      min="0"
      step="any"
      aria-label={name + ' percent'}
      aria-invalid={!!error}
      aria-describedby={error ? errorId : undefined}
      {disabled}
      placeholder={error ? '' : String(normal)}
      style:--digits={Math.min(7, String(amount ?? normal).length)}
      {@attach showNumber(amount, normal)}
      onkeydown={adjust}
      oninput={(e) => draft.setValue(id, field, readNumber(e.currentTarget, 100))}
    /><span>%</span>
  </label>
  {#if error}<FieldError id={errorId} message={error} />{/if}
</div>

<style>
  .slider {
    display: flex;
    align-items: center;
    gap: 7px;
    min-width: 0;
    padding: 0 9px;
  }
  .disabled {
    opacity: 0.66;
  }
  .legend {
    display: none;
  }
  .rail {
    position: relative;
    flex: 1;
    min-width: 0;
    display: grid;
    align-items: center;
  }
  .rail:before,
  .rail:after {
    content: '';
    pointer-events: none;
    position: absolute;
  }
  .rail:before {
    height: 5px;
    top: calc(50% - 12px);
    left: 6px;
    right: 5px;
    background: repeating-linear-gradient(
      90deg,
      #161617 0 2px,
      #ffffff32 2px 3px,
      transparent 3px calc(100% / 12)
    );
  }
  .rail:after {
    height: 9px;
    inset-inline: 0;
    top: calc(50% - 4.5px);
    background: linear-gradient(90deg, var(--amber) var(--position), #1e1d1f var(--position));
    box-shadow:
      0 1px #ffffff38,
      inset 0 2px 2px #000a,
      inset 0 -1px #0005;
  }
  input {
    background: transparent;
    border: 0;
    min-height: 0;
    color: inherit;
    padding: 0;
    font: inherit;
  }
  input[type='range'] {
    appearance: none;
    cursor: pointer;
    z-index: 1;
    min-height: 36px;
  }
  input:disabled {
    opacity: 1;
    cursor: default;
  }
  .rail {
    --thumb:
      repeating-linear-gradient(90deg, transparent 0 2px, #24242433 2px 3px),
      linear-gradient(#eee, #bbb 45%, #888);
    --shape: polygon(0 35%, 50% 0, 100% 35%, 100% 100%, 0 100%);
  }
  input::-webkit-slider-thumb {
    appearance: none;
    width: 14px;
    height: 18px;
    background: var(--thumb);
    clip-path: var(--shape);
  }
  input::-moz-range-thumb {
    border: none;
    width: 14px;
    height: 18px;
    background: var(--thumb);
    clip-path: var(--shape);
  }
  .amount {
    color: inherit;
    gap: 0;
    font-size: inherit;
    display: flex;
    align-items: center;
    flex: none;
    background: #242325;
    padding: 0 5px 0 2px;
    font-weight: 650;
    box-shadow:
      inset 0 2px 2px #0006,
      0 1px #fff2;
  }
  .amount input {
    min-width: calc(var(--digits) * 1ch + 2px);
    width: 31px;
    height: 28px;
    text-align: right;
    padding-right: 2px;
  }
  .amount input::placeholder {
    opacity: 1;
    color: inherit;
  }
  .amount.invalid {
    outline: 1px solid var(--mod-negative);
  }
  .changed .amount {
    color: var(--gold);
  }
  .amount:focus-within input {
    width: 6ch;
  }
  @container generation (max-width:900px) {
    .slider {
      gap: 4px;
      padding-inline: 5px;
      font-size: 11px;
    }
    .amount input {
      width: 26px;
    }
  }
  @container generation (max-width:669px) {
    .slider {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 0;
      padding: 5px 7px;
    }
    .legend {
      display: block;
      color: var(--dim);
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .rail {
      grid-column: 1/-1;
      grid-row: 2;
    }
  }
  @container generation (max-width:410px) {
    .slider {
      padding-inline: 3px;
      font-size: 10px;
    }
    .legend {
      font-size: 9px;
      letter-spacing: -0.1px;
    }
    .amount {
      padding-inline: 1px 2px;
    }
    .amount input {
      width: 23px;
    }
  }
  @media (pointer: coarse) {
    input[type='range'] {
      min-height: 44px;
    }
    .amount input {
      height: 34px;
    }
    .amount input:focus {
      font-size: 16px;
      width: 35px;
      min-width: min(5ch, calc(var(--digits) * 1ch + 2px));
    }
  }
</style>
