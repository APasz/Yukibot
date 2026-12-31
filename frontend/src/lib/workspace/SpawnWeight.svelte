<script lang="ts">
  import { sameValue } from '../json';
  import ChoiceLatch from '../ChoiceLatch.svelte';
  import FieldError from '../FieldError.svelte';
  import Icon from '../Icon.svelte';
  import Slider from '../Slider.svelte';
  import SpawnPolicy from './SpawnPolicy.svelte';
  import { readNumber, showNumber } from './number-input';
  import {
    adjustment,
    scopeAt,
    policyName,
    displayName,
    editRule,
    resolve,
    weightError,
    weightScale,
    type PoolsField,
    type Config,
    type Node,
    type Targets,
  } from './spawn-pools';

  let {
    field,
    saved,
    node,
    name,
    targets,
    memberships,
    disabled,
    inspector = false,
    invalidPolicy,
    update,
  }: {
    field: PoolsField;
    saved: Config;
    node: Node;
    name: string;
    targets: Targets;
    memberships: Map<string, string[]>;
    disabled: boolean;
    inspector?: boolean;
    invalidPolicy?: 'invalid' | 'review';
    update: (value: Config) => void;
  } = $props();

  const id = $props.id();
  const label = $derived(displayName(name));
  const result = $derived(resolve(field.value, node, targets, name, memberships));
  const original = $derived(adjustment(scopeAt(saved, node.location), targets, name));
  const changed = $derived(!sameValue(original, result.rule));
  const explicit = $derived(result.rule.percent != null);
  const weight = $derived(result.weight);
  const validSource = $derived(!weightError(label, result.percent));
  const inheritedWeight = $derived(validSource ? result.percent + '%' : '—');
  const error = $derived(explicit ? weightError(label, weight) : undefined);
  let expanded = $state(false);
  $effect(() => {
    if (invalidPolicy) expanded = true;
  });

  function edit(patch: Partial<typeof original>) {
    const next = editRule(field.value, node.location, targets, name, patch, saved);
    if (next !== field.value) update(next);
  }
  function setPercent(percent: number | null) {
    edit({ percent });
  }
</script>

<div class="weights" class:explicit class:changed>
  <button
    class="name"
    data-tooltip={name}
    aria-expanded={inspector ? undefined : expanded}
    disabled={inspector}
    onclick={() => (expanded = !expanded)}
  >
    {#if !inspector}<Icon name="chevron-down" />{/if}
    <span
      >{label}
      {#if inspector}<small>{node.title}</small>{/if}
      {#if result.rule.replacement !== 'inherit'}<small>{policyName(result.rule.replacement)}</small
        >{/if}
      <small class="source">{inheritedWeight} · {result.source}</small>
    </span>
  </button>
  <div class="inherited"><span>{inheritedWeight}</span>{result.source}</div>
  <div class="weight">
    <div class="slider">
      <Slider
        label={label + ' weight slider'}
        scale={weightScale}
        value={weight}
        valueText={error || !Number.isFinite(weight) ? undefined : weight + '% of original weight'}
        stepCustom={(direction) => {
          const next = weight + (direction === 'higher' ? 1 : -1);
          if (!error && next >= weightScale.min && Number.isSafeInteger(next)) setPercent(next);
        }}
        {disabled}
        update={setPercent}
      />
    </div>
    <input
      aria-label={label + ' weight percentage'}
      aria-describedby={error ? id : undefined}
      aria-invalid={!!error}
      type="number"
      min={weightScale.min}
      step={weightScale.step}
      required
      {disabled}
      {@attach showNumber(weight)}
      oninput={(event) => setPercent(readNumber(event.currentTarget) ?? NaN)}
    />%
    {#if error}<FieldError {id} message={error} />{/if}
  </div>
  <ChoiceLatch
    compact
    label={label + ' weight'}
    options={['Inherit', 'Override']}
    disabled={disabled || (!explicit && !validSource)}
    bind:checked={() => explicit, (on) => setPercent(on ? result.percent : null)}
  />
</div>
{#if expanded || inspector}
  <div class="policy">
    <small
      >{targets === 'families' ? field.families[name]!.map(displayName).join(', ') : name}</small
    >
    <span
      data-tooltip={result.replacement === 'inherit'
        ? 'Inherit uses the entity default.'
        : 'Inherit uses ' + policyName(result.replacement) + '.'}>Replacement</span
    >
    <SpawnPolicy
      label={label + ' replacement'}
      groups={field.replacements}
      {disabled}
      invalid={!!invalidPolicy}
      value={result.rule.replacement}
      update={(replacement) => edit({ replacement })}
    />
    {#if changed}
      <button
        class="undo"
        aria-label={'Undo ' + label + ' rule'}
        data-tooltip="Undo rule"
        {disabled}
        onclick={() =>
          edit({ percent: original.percent ?? null, replacement: original.replacement })}
        ><Icon name="undo" /></button
      >
    {/if}
  </div>
{/if}

<style>
  .weights {
    --slider-borders: 0;
    display: grid;
    grid-template-columns: var(--weights);
    align-items: stretch;
    border-bottom: 1px solid var(--mod-border);
    --latch-divider: 0 0 0 1px;
    --latch-font-size: 0.74rem;
  }
  button.name {
    display: flex;
    justify-content: start;
    text-align: start;
    white-space: normal;
    overflow-wrap: anywhere;
    gap: 5px;
    min-width: 0;
    padding: 4px 8px;
    border: 0;
    color: var(--mod-text);
    opacity: 1;
    font-size: 0.82rem;
  }
  .name :global(svg) {
    flex: none;
    color: var(--mod-muted);
    width: 13px;
  }
  .name[aria-expanded='false'] :global(svg) {
    transform: rotate(-90deg);
  }
  .explicit,
  .policy {
    background: var(--mod-accent-surface);
  }
  .undo {
    align-self: stretch;
    border: 0;
    border-left: 1px solid var(--mod-border);
  }
  .changed .name {
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  small {
    display: block;
    font-weight: 400;
    overflow-wrap: anywhere;
    color: var(--mod-accent-text);
  }
  .source {
    display: none;
    color: var(--mod-muted);
  }
  .inherited,
  .weight,
  .policy {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 0.78rem;
    min-width: 0;
    padding-right: 8px;
  }
  .inherited {
    color: var(--mod-muted);
    overflow-wrap: anywhere;
  }
  .inherited span {
    color: var(--mod-text);
    padding-right: 8px;
    border-right: 1px solid var(--mod-border-hot);
  }
  .weight {
    gap: 4px;
    border-inline-start: 1px solid var(--mod-border);
    position: relative;
  }
  .slider {
    flex: 1;
    min-width: 0;
    display: grid;
    align-self: stretch;
  }
  .weights:not(.explicit) .slider:not(:hover, :focus-within) {
    opacity: 0.5;
  }
  .weight input {
    align-self: stretch;
    width: 4rem;
    padding: 0 4px;
    text-align: right;
    border: 0;
    border-left: 1px solid var(--mod-border);
    background: transparent;
    font-size: 0.85rem;
  }
  .policy {
    border-bottom: 1px solid var(--mod-border-hot);
    padding: 0 0 0 12px;
    flex-wrap: wrap;
  }
  .policy small {
    flex: 1 1 9rem;
    padding-block: 5px;
  }
  .policy :global(select) {
    flex: 1 1 9rem;
  }
  @container rules (width < 730px) {
    .inherited {
      display: none;
    }
    .source {
      display: block;
    }
  }
  @container rules (width < 510px) {
    .policy small {
      flex-basis: 100%;
      padding-bottom: 0;
    }
    .policy :global(select) {
      max-width: none;
      flex-basis: 6rem;
    }
    .weight {
      grid-row: 2;
      grid-column: 1/-1;
      border-top: 1px solid var(--mod-border);
    }
  }
</style>
