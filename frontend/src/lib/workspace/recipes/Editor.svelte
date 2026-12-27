<script lang="ts">
  import Icon from '../../Icon.svelte';
  import table from '../../../../../resources/artwork/minecraft/crafting-table.png?url';
  import { readNumber, showNumber } from '../number-input';
  import Item from './Item.svelte';
  import {
    capacity,
    crafting,
    cooking,
    filterKeys,
    filterLabels,
    groups,
    kinds,
    label,
    maxStack,
    nextSlot,
    normalize,
    place,
    recipeKinds,
    setKind,
    side,
    token,
    type Cell,
    type Draft,
    type Kind,
    type Slot,
    type Target,
  } from './model';

  let {
    draft = $bindable(),
    editable,
    target = $bindable(),
    manual,
    onstart,
    ondropcell,
  }: {
    draft: Draft;
    editable: boolean;
    target: Target;
    manual: (kind: Cell['kind']) => void;
    onstart: (event: DragEvent, source: Slot) => void;
    ondropcell: (event: DragEvent, destination: Slot) => void;
  } = $props();
  const id = $props.id();
  const multi = $derived(crafting(draft.kind));
  const cells = $derived(multi ? draft.cells : [draft.input]);
  const used = $derived(cells.filter(Boolean).length);
  const rows = $derived(groups(cells));
  function choose(i: Slot) {
    if (!editable) return;
    if (target === i) {
      if (i !== 'output') place(draft, i, null);
      target = null;
    } else target = i;
  }
  function removeSlots(slots: number[]) {
    for (const index of slots) place(draft, index, null);
    target = null;
  }
  function selectType(kind: Kind) {
    setKind(draft, kind);
    target = kind !== 'remove' && !draft.output ? 'output' : null;
  }
</script>

{#snippet slot(cell: Cell | null, i: Slot)}
  {@const output = i === 'output'}
  {@const focus = editable && target === i}
  {@const next = editable && target === null && i === nextSlot(draft) && !cell}
  {@const name = i === 'output' ? 'Output' : 'Slot ' + (i + 1)}
  <button
    class="slot"
    class:output
    class:next
    class:focused={focus}
    aria-label={name + ' · ' + (cell ? token(cell) : 'Empty')}
    aria-pressed={focus}
    data-tooltip={focus && cell && !output
      ? 'Clear ' + token(cell)
      : name + (cell ? ' · ' + token(cell) : '')}
    disabled={!editable}
    draggable={editable && !!cell}
    onclick={() => choose(i)}
    onkeydown={(e) => {
      if (e.key === 'Delete' || e.key === 'Backspace') {
        e.preventDefault();
        place(draft, i, null);
        target = i;
      }
    }}
    ondragstart={(e) => onstart(e, i)}
    ondragover={(e) => {
      if (editable) e.preventDefault();
    }}
    ondrop={(e) => ondropcell(e, i)}
  >
    {#if cell}
      <span class="item"><Item {cell} /></span>
      {#if focus && !output}<span class="clear"><Icon name="close" /></span>
      {:else if output && draft.count > 1}<span class="quantity">{draft.count}</span>{/if}
    {:else if editable && (next || focus || output)}<Icon name="plus" />{/if}
  </button>
{/snippet}

{#snippet quantity(name: string, count: number, max: number, change: (n: number) => void)}
  {#if editable}
    <div class="stepper">
      <button
        aria-label={'Decrease ' + name}
        disabled={count <= 1}
        onclick={() => change(count - 1)}><Icon name="minus" /></button
      >
      <b>{count}</b>
      <button
        aria-label={'Increase ' + name}
        disabled={count >= max}
        onclick={() => change(count + 1)}><Icon name="plus" /></button
      >
    </div>
  {:else}<b>×{count}</b>{/if}
{/snippet}

<div class="bar typebar">
  <h2><img src={table} alt="" />{multi ? 'Crafting' : 'Recipe'}</h2>
  <select
    disabled={!editable}
    aria-label="Recipe type"
    value={draft.kind}
    onchange={(e) => selectType(e.currentTarget.value as Kind)}
  >
    {#each recipeKinds as kind}<option value={kind}>{kinds[kind]}</option>{/each}
  </select>
</div>
{#if draft.kind === 'remove'}
  <div class="conditions">
    <b>Remove matching recipes</b>
    <small>All filled conditions must match. Use # for item tags.</small>
    {#each filterKeys as key}
      <label
        >{filterLabels[key]}
        <input
          disabled={!editable}
          value={draft.filter[key]}
          list={key === 'recipe_type' ? id : undefined}
          placeholder={key === 'mod'
            ? 'minecraft'
            : key === 'recipe_type'
              ? 'shaped'
              : key === 'id'
                ? 'minecraft:compass'
                : 'minecraft:iron_ingot'}
          onfocus={() => {
            if (key === 'input' || key === 'output') target = key === 'input' ? null : 'output';
          }}
          oninput={(e) => (draft.filter[key] = normalize(e.currentTarget.value))}
        />
      </label>
    {/each}
    <datalist {id}
      >{#each recipeKinds as kind}{#if kind !== 'remove'}<option value={kind}>{kinds[kind]}</option
          >{/if}{/each}</datalist
    >
  </div>
{:else}
  <div class="craft-zone">
    <div class="pattern" style:--side={side} class:single={!multi}>
      {#each cells as cell, i}{@render slot(cell, i)}{/each}
    </div>
    <span class="arrow" aria-hidden="true"></span>
    {@render slot(draft.output ? { kind: 'item', id: draft.output } : null, 'output')}
  </div>
  {#if cooking(draft.kind)}
    <div class="options">
      <label
        >Experience<input
          disabled={!editable}
          type="number"
          min="0"
          step="any"
          placeholder="Default"
          {@attach showNumber(draft.experience ?? null)}
          oninput={(event) => (draft.experience = readNumber(event.currentTarget) ?? undefined)}
        /></label
      >
      <label
        >Time in ticks<input
          disabled={!editable}
          type="number"
          min="0"
          step="1"
          placeholder="Default"
          {@attach showNumber(draft.ticks ?? null)}
          oninput={(event) => (draft.ticks = readNumber(event.currentTarget) ?? undefined)}
        /></label
      >
    </div>
  {/if}
  <div class="summary">
    <div>
      <strong>{draft.output ? label(draft.output) : 'Output'}</strong>
      <code>{draft.output || 'Choose an output item'}</code>
    </div>
    {@render quantity('output quantity', draft.count, maxStack, (n) => (draft.count = n))}
  </div>
  <div class="bar ingredients">
    <b>Ingredients</b><small>{used} / {multi ? capacity : 1}</small>
    {#if editable}
      <button
        data-tooltip={target === 'output'
          ? 'Enter an output item ID'
          : 'Enter an ingredient item ID'}
        onclick={() => manual('item')}>Item ID</button
      >
      <button onclick={() => manual('tag')}><Icon name="tag" />Use tag</button>
    {/if}
  </div>
  {#each rows as { cell, slots } (token(cell))}
    {@const name = cell.kind === 'tag' ? token(cell) : label(cell.id)}
    <div class="ingredient" class:active={typeof target === 'number' && slots.includes(target)}>
      <button
        class="name"
        data-tooltip={token(cell)}
        disabled={!editable}
        onclick={() => choose(slots[0])}
      >
        <span class="thumb"><Item {cell} /></span>{name}
      </button>
      {#if multi}
        {@render quantity(name, slots.length, capacity - used + slots.length, (n) => {
          if (n < slots.length) removeSlots([slots[slots.length - 1]!]);
          else place(draft, null, cell);
          target = null;
        })}
      {/if}
      {#if editable}<button
          class="remove"
          aria-label={'Remove ' + name}
          onclick={() => removeSlots(slots)}><Icon name="close" /></button
        >{/if}
    </div>
  {/each}
{/if}

<style>
  .typebar.bar {
    background: var(--mod-card);
  }
  .typebar select {
    flex: 0 1 46%;
    font-weight: 600;
  }
  .craft-zone {
    display: flex;
    gap: 9px;
    align-items: center;
    justify-content: space-evenly;
    padding: 11px 9px;
    min-height: 158px;
  }
  .pattern {
    display: grid;
    grid-template-columns: repeat(var(--side), 1fr);
    width: clamp(138px, 16cqw, 162px);
    flex: none;
  }
  .pattern.single {
    grid-template-columns: 1fr;
    width: 66px;
  }
  .slot {
    position: relative;
    display: grid;
    place-items: center;
    aspect-ratio: 1;
    min-width: 0;
    min-height: 0;
    width: 100%;
    border: 0;
    padding: 0;
    background: var(--iron);
    box-shadow:
      inset 2px 2px var(--mod-bg),
      inset -2px -2px var(--rim);
  }
  .slot.output {
    width: 70px;
    flex: none;
    border: 3px solid var(--rim);
    background: var(--slot);
  }
  .slot.next,
  .slot:enabled:hover {
    background: color-mix(in srgb, var(--mod-accent) 16%, var(--iron));
    color: var(--mod-accent-text);
  }
  .slot.focused {
    background: var(--mod-accent-surface);
    box-shadow: inset 0 0 0 2px var(--mod-accent);
    border-color: var(--mod-accent);
  }
  .slot:disabled,
  .name:disabled,
  .typebar select:disabled {
    opacity: 1;
    color: var(--mod-text);
  }
  .item {
    position: absolute;
    inset: 11%;
    display: grid;
    place-items: center;
  }
  .clear {
    position: absolute;
    top: 0;
    right: 0;
    background: var(--mod-accent-surface);
    display: flex;
  }
  .arrow {
    width: 44px;
    height: 25px;
    background: var(--mod-muted);
    clip-path: polygon(
      0 34%,
      60% 34%,
      60% 0,
      72% 0,
      72% 14%,
      83% 14%,
      83% 28%,
      93% 28%,
      93% 42%,
      100% 42%,
      100% 58%,
      93% 58%,
      93% 72%,
      83% 72%,
      83% 86%,
      72% 86%,
      72% 100%,
      60% 100%,
      60% 66%,
      0 66%
    );
  }
  .conditions,
  .options {
    display: grid;
    gap: 8px;
    padding: 10px;
    border-bottom: var(--rule);
    font-size: 0.82rem;
  }
  .options {
    grid-template-columns: 1fr 1fr;
    border-top: var(--rule);
    border-bottom: 0;
  }
  label {
    display: grid;
    gap: 4px;
    min-width: 0;
    color: var(--mod-muted);
    font-size: 0.76rem;
  }
  .summary,
  .ingredient {
    display: flex;
    align-items: center;
    gap: 6px;
    border-bottom: var(--rule);
    padding: 3px 4px 3px 10px;
    font-size: 0.8rem;
  }
  .summary {
    background: var(--mod-card-2);
    border-top: var(--rule);
    padding: 8px 10px;
  }
  .summary > div:first-child {
    flex: 1;
    min-width: 0;
  }
  .summary strong {
    font-size: 0.9rem;
  }
  .summary code {
    display: block;
    font-size: 0.7rem;
    color: var(--mod-muted);
  }
  .bar.ingredients {
    background: var(--mod-card);
    min-height: 33px;
    padding-left: 10px;
    align-items: center;
    gap: 7px;
  }
  .ingredients b {
    font-size: 0.76rem;
  }
  .ingredients small {
    margin-right: auto;
  }
  .bar.ingredients button {
    min-height: 32px;
    align-self: stretch;
    padding: 3px 8px;
  }
  .active {
    background: var(--mod-accent-wash);
    box-shadow: inset 2px 0 var(--mod-accent);
  }
  .ingredient button {
    border: 0;
    background: transparent;
    min-height: 30px;
    padding: 3px;
  }
  .ingredient .name {
    padding: 0;
    justify-content: flex-start;
    gap: 7px;
    text-align: left;
    flex: 1;
    min-width: 0;
    white-space: normal;
    font-size: 0.78rem;
    overflow-wrap: anywhere;
  }
  .name:hover:enabled {
    color: var(--mod-accent-text);
  }
  .remove {
    color: var(--mod-muted);
    width: 26px;
  }
  .remove:hover:enabled {
    color: var(--mod-negative-text);
  }
  .stepper {
    display: flex;
    align-items: center;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-bg);
    flex: none;
  }
  .stepper b {
    min-width: 27px;
    text-align: center;
    font-size: 0.8rem;
    font-weight: 600;
  }
  .stepper button {
    padding: 0;
    width: 30px;
    min-height: 30px;
    border: 0;
    background: var(--mod-card-2);
  }
  .stepper button:enabled:hover {
    background: var(--mod-accent-surface);
  }
  @container bench (width < 650px) {
    .pattern:not(.single) {
      width: 132px;
    }
    .craft-zone {
      min-height: 148px;
      padding-block: 8px;
    }
  }
  @media (pointer: coarse) {
    .stepper button,
    .ingredient button,
    .bar.ingredients button {
      min-height: 44px;
    }
    .stepper button,
    .remove {
      width: 44px;
    }
    .ingredient {
      gap: 3px;
      padding: 0 1px 0 6px;
    }
    .name {
      flex-wrap: wrap;
    }
  }
</style>
