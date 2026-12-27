<script lang="ts">
  import FieldError from '../../FieldError.svelte';
  import { tick } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import Icon from '../../Icon.svelte';
  import { settingsPage } from '../settings-list';
  import { checkNames, orderedIndices, trimName, type Order } from './names';
  import type { Draft } from './draft.svelte';

  let {
    draft,
    locked,
    locate,
    located,
  }: {
    draft: Draft;
    locked: boolean;
    locate?: (index: number) => void;
    located?: number;
  } = $props();

  const pageSize = 32;
  const id = $props.id();
  let input = $state<HTMLInputElement>();
  let cloud: HTMLDivElement;
  let entry = $state('');
  const name = $derived(trimName(entry));
  const entryError = $derived(name && checkNames(draft.group, [name]).error);
  let query = $state('');
  let order = $state<Order>('original');
  let page = $state(0);
  // Indices identify occurrences only while the underlying list is unchanged.
  const selected = $derived.by(() => {
    if (!locate) void draft.names;
    return new SvelteSet<number>();
  });
  const ordered = $derived(orderedIndices(draft.names, draft.index.positions, order, !!locate));
  const search = $derived(query.trim().toLowerCase());
  const filtered = $derived.by(() => {
    const term = search;
    if (!term) return ordered;
    const names = draft.names;
    return ordered.filter((i) => names[i]!.toLowerCase().includes(term));
  });
  const { rows, start, limit } = $derived(settingsPage(filtered, pageSize, page));
  const hidden = $derived(selected.size - rows.filter((index) => selected.has(index)).length);
  const match = $derived(
    located === undefined ? undefined : draft.index.positions.get(draft.names[located]!),
  );

  async function navigate(index = 0, bottom = false) {
    page = Math.floor(index / pageSize);
    await tick();
    if (cloud) cloud.scrollTop = bottom ? cloud.scrollHeight : 0;
  }

  function add(event: SubmitEvent) {
    event.preventDefault();
    if (!name || entryError || locked) return;
    draft.edit([...draft.names, name]);
    entry = query = '';
    order = 'original';
    void navigate(draft.names.length - 1, true);
    input?.focus();
  }

  function choose(index: number) {
    if (locate) return locate(index);
    if (locked) return;
    if (selected.has(index)) selected.delete(index);
    else selected.add(index);
  }

  function remove() {
    if (locked || !selected.size) return;
    draft.edit(draft.names.filter((_, index) => !selected.has(index)));
  }
</script>

<div class="mosaic validated-fields" class:preview={!!locate}>
  <div class="tools">
    {#if locate}
      <h3><Icon name="grid" />Live mosaic</h3>
      <button
        aria-pressed={order === 'duplicates'}
        onclick={() => {
          order = order === 'duplicates' ? 'original' : 'duplicates';
          void navigate();
        }}><Icon name="repeat" />Duplicates</button
      >
    {:else if !locked}
      <form onsubmit={add}>
        <input
          bind:this={input}
          aria-label="Add a name"
          aria-invalid={!!entryError}
          aria-describedby={entryError ? id : undefined}
          placeholder="Add a name"
          autocomplete="off"
          bind:value={entry}
        />
        <button type="submit" disabled={!name || !!entryError}><Icon name="plus" />Add</button>
      </form>
    {/if}
    <label
      ><Icon name="search" /><input
        type="search"
        aria-label="Filter names"
        placeholder="Filter names"
        bind:value={query}
        oninput={() => navigate()}
      /></label
    >
    {#if !locate}
      <select aria-label="Sort names" bind:value={order} onchange={() => navigate()}>
        <option value="original">Original order</option>
        <option value="ascending">A to Z</option>
        <option value="descending">Z to A</option>
        <option value="duplicates">Duplicates</option>
      </select>
    {/if}
  </div>
  {#if entryError && !locked}
    <FieldError {id} message={entryError} />
  {/if}
  <div class="cloud" bind:this={cloud}>
    {#each rows as index (index)}
      {@const name = draft.names[index]!}
      {@const repeats = draft.index.positions.get(name)!.length}
      <button
        class="chip"
        aria-pressed={locate || locked ? undefined : selected.has(index)}
        disabled={locked && !locate}
        aria-label={locate ? 'Locate ' + name + ' in raw text' : name}
        class:highlight={located !== undefined && draft.names[located] === name}
        onclick={() => choose(index)}
      >
        {#if selected.has(index)}<span class="tick"><Icon name="check" /></span>{/if}
        {#if draft.index.added.has(index)}<span class="added" data-tooltip="Added in this draft"
            ><Icon name="plus" /></span
          >{/if}
        <span>{name}</span>
        {#if repeats > 1}
          <small data-tooltip={repeats + ' occurrences'}
            >{#if locate}×{repeats}{:else}<Icon name="repeat" />{/if}</small
          >
        {/if}
      </button>
    {:else}
      <span class="muted"
        >{draft.syntaxError
          ? 'Check the raw text.'
          : search
            ? 'No matching names.'
            : order === 'duplicates'
              ? 'No repeated names.'
              : 'No names yet.'}</span
      >
    {/each}
  </div>
  <div class="status">
    <span aria-live="polite">
      {#if selected.size}
        <strong>{selected.size} selected</strong>{hidden ? ' · ' + hidden + ' hidden' : ''}
      {:else if located !== undefined && match && draft.spans[located]}
        Line {draft.spans[located].line}
        {#if match.length > 1}
          · Match {match.indexOf(located) + 1} of {match.length}{/if}
      {:else if search || order === 'duplicates'}
        {filtered.length} {filtered.length === 1 ? 'match' : 'matches'}
      {:else if locate}
        <Icon name="search" />Select a name to find it in the text.
      {:else}
        <Icon name="repeat" />Repeated names are more likely to appear.
      {/if}
    </span>
    {#if selected.size}
      <div class="action-group">
        <button onclick={() => selected.clear()}>Clear</button>
        <button class="danger" disabled={locked} aria-label="Remove selected" onclick={remove}
          ><Icon name="trash" />Remove</button
        >
      </div>
    {/if}
    {#if filtered.length > limit}
      <div class="pager action-group">
        <span>{start / limit + 1} / {Math.ceil(filtered.length / limit)}</span>
        <button aria-label="Previous page" disabled={!start} onclick={() => navigate(start - limit)}
          ><Icon name="arrow-left" /></button
        >
        <button
          aria-label="Next page"
          disabled={start + limit >= filtered.length}
          onclick={() => navigate(start + limit)}><Icon name="arrow-right" /></button
        >
      </div>
    {/if}
  </div>
</div>

<style>
  .mosaic {
    display: flex;
    flex: 1 1 0;
    flex-direction: column;
    height: var(--name-height);
    min-width: 0;
    container: mosaic / inline-size;
  }
  .preview {
    border-left: var(--rule);
  }
  .tools,
  form,
  label,
  h3,
  .status,
  .status span {
    display: flex;
    min-width: 0;
  }
  .tools {
    flex-shrink: 0;
    border-bottom: var(--rule);
    min-height: var(--control-height);
  }
  .tools :is(button, input, select) {
    border: 0;
    background: transparent;
    font-size: 0.8rem;
  }
  .tools > * + *,
  .tools form button {
    border-left: var(--rule);
  }
  form {
    flex: 1.25;
  }
  .tools form button,
  .tools button[aria-pressed='true'] {
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
  }
  .tools button[aria-pressed='true'] {
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .tools button:hover:enabled {
    background: var(--mod-accent-surface);
  }
  label {
    align-items: center;
    flex: 1;
    padding-left: 11px;
    color: var(--mod-muted);
  }
  .tools select {
    width: 9rem;
  }
  h3 {
    align-items: center;
    margin: 0;
    padding: 0 12px;
    font-size: 0.84rem;
    gap: 8px;
    flex: 1;
  }
  h3 :global(.icon) {
    color: var(--mod-accent-text);
  }
  .preview label {
    max-width: 11rem;
  }
  .cloud {
    display: flex;
    align-items: flex-start;
    align-content: flex-start;
    flex-wrap: wrap;
    gap: 7px;
    padding: 15px;
    flex: 1;
    overflow: auto;
    min-height: 0;
  }
  .chip {
    position: relative;
    gap: 7px;
    max-width: 100%;
    padding: 6px 15px;
    background: var(--mod-card-2);
    border-color: var(--mod-border);
    font-size: 0.92rem;
    font-weight: 600;
    white-space: normal;
    text-align: left;
  }
  .chip:disabled {
    opacity: 1;
  }
  .chip[aria-pressed='true'],
  .chip.highlight {
    color: var(--mod-accent-text);
    border-color: var(--mod-accent);
    background: var(--mod-accent-surface);
  }
  .tick {
    display: flex;
    position: absolute;
    right: -1px;
    top: -1px;
    background: var(--mod-accent);
    color: var(--mod-control-foreground);
  }
  .chip :global(.icon) {
    width: 14px;
    height: 14px;
  }
  .added,
  small {
    display: flex;
    color: var(--mod-positive);
  }
  small {
    color: var(--mod-accent-text);
    font-weight: 700;
  }
  .preview .chip {
    font-size: 0.82rem;
    font-weight: 550;
    min-height: 35px;
    padding: 5px 10px;
  }
  .preview .cloud {
    gap: 6px;
    padding: 12px;
  }
  .status {
    flex-wrap: wrap;
    align-items: stretch;
    border-top: var(--rule);
    min-height: var(--control-height);
    font-size: 0.76rem;
    color: var(--mod-muted);
  }
  .status span {
    align-items: center;
    padding: 6px 11px;
    gap: 6px;
  }
  .status > span {
    margin-right: auto;
  }
  .status strong {
    color: var(--mod-text);
  }
  .action-group {
    border: 0;
    border-left: var(--rule);
  }
  .pager {
    margin-left: auto;
  }
  .pager button {
    padding: 0;
    min-width: var(--control-height);
  }
  @container mosaic (width < 560px) {
    .tools {
      flex-wrap: wrap;
    }
    form {
      flex-basis: 100%;
      border-bottom: var(--rule);
    }
    .tools form + label {
      border-left: 0;
    }
    .tools select {
      width: 8.1rem;
    }
    .chip {
      font-size: 0.87rem;
      padding-inline: 11px;
    }
    .cloud {
      padding: 10px;
      gap: 6px;
    }
    .preview .tools button {
      padding-inline: 8px;
    }
  }
  @media (pointer: coarse) {
    .preview .chip {
      min-height: 44px;
    }
    .tools input {
      font-size: 1rem;
    }
  }
</style>
