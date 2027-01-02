<script lang="ts">
  import ToggleRail from '../../ToggleRail.svelte';
  import FieldError from '../../FieldError.svelte';
  import { tick } from 'svelte';
  import { SvelteMap, SvelteSet } from 'svelte/reactivity';
  import Icon from '../../Icon.svelte';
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

  const id = $props.id();
  let input = $state<HTMLInputElement>();
  let cloud: HTMLDivElement;
  let viewport = $state<DOMRectReadOnly>();
  let entry = $state('');
  const name = $derived(trimName(entry));
  const entryError = $derived(name && checkNames(draft.group, [name]).error);
  let query = $state('');
  let order = $state<Order>('original');
  const duplicates = $derived(order === 'duplicates');
  type PageAnchor = { start: number } | { end: number };
  let page = $state.raw<PageAnchor>({ start: 0 });
  // Indices identify occurrences only while the underlying list is unchanged.
  const selected = $derived.by(() => {
    if (!locate) void draft.names;
    return new SvelteSet<number>();
  });
  const ordered = $derived(orderedIndices(draft.names, draft.index.positions, order, !!locate));
  const search = $derived(trimName(query).toLowerCase());
  const filtered = $derived.by(() => {
    const term = search;
    if (!term) return ordered;
    const names = draft.names;
    return ordered.filter((i) => names[i]!.toLowerCase().includes(term));
  });
  // Keep page boundaries reversible even when neighbouring names wrap differently.
  const pages = $derived.by(() => {
    void viewport;
    void filtered;
    return { next: new SvelteMap<number, number>(), previous: new Map<number, number>() };
  });
  const total = $derived(filtered.length);
  const backwards = $derived('end' in page || page.start >= total);
  const boundary = $derived(Math.min(total, 'start' in page ? page.start : page.end));
  const measuredEnd = $derived(backwards ? undefined : pages.next.get(boundary));
  // After a resize, try the first page if it might contain the current first name.
  let tryFirst = $derived(!pages.next.size);
  let sample = $state(32);
  const start = $derived.by(() => {
    if (backwards) return Math.max(0, boundary - sample);
    return tryFirst && boundary < sample ? 0 : boundary;
  });
  const end = $derived(backwards ? boundary : (measuredEnd ?? Math.min(total, start + sample)));
  const rows = $derived(filtered.slice(start, end));
  const hidden = $derived.by(() => {
    if (!selected.size) return 0;
    let count = selected.size;
    for (const index of rows) if (selected.has(index)) count--;
    return count;
  });
  const match = $derived(
    located === undefined ? undefined : draft.index.positions.get(draft.names[located]!),
  );

  /** The chips stretch to the height of their flex row, so their bottoms are ordered. */
  function measurePage(height: number) {
    const chips = cloud.children;
    const last = chips.length - 1;
    const bounds = (i: number) => chips[backwards ? last - i : i]!.getBoundingClientRect();
    const leading = bounds(0);
    // A tab can be hidden before ResizeObserver delivers its zero-sized box.
    if (!leading.height) return;
    const used = bounds(last).bottom - leading.top;
    if (used <= height) {
      // Include one extra row to find the break without mounting the whole list.
      const count = chips.length;
      const estimate = Math.ceil((count * (height + leading.height)) / used);
      return { count, nextSample: Math.min(count * 2, estimate) };
    }
    let low = 0;
    let high = last;
    while (low < high) {
      const middle = Math.floor((low + high) / 2);
      if (bounds(middle).bottom - leading.top > height) high = middle;
      else low = middle + 1;
    }
    return { count: low, nextSample: low + 1 };
  }

  $effect(() => {
    if (!viewport?.height || !rows.length || measuredEnd !== undefined) return;
    const fit = measurePage(viewport.height);
    if (!fit) return;
    const { count, nextSample } = fit;
    if (!backwards && start < boundary && count <= boundary) {
      tryFirst = false;
      return;
    }
    if (count === rows.length) {
      if (backwards ? start > 0 : end < total) {
        sample = nextSample;
        return;
      }
      // A resize or edit can leave room for names on the other side of the old boundary.
      if (!pages.next.size && (start || end < total)) {
        page = backwards ? { start: 0 } : { end: total };
        return;
      }
    } else {
      sample = nextSample;
    }
    // An exceptionally tall name gets a scrollable page of its own.
    const size = Math.max(1, count);
    const first = backwards ? end - size : start;
    const after = first + size;
    pages.next.set(first, after);
    pages.previous.set(after, first);
    if (backwards || first !== boundary) page = { start: first };
  });

  async function navigate(target: PageAnchor = { start: 0 }) {
    const previous = 'end' in target ? pages.previous.get(target.end) : undefined;
    page = previous === undefined ? target : { start: previous };
    await tick();
    if (cloud) cloud.scrollTop = 'end' in target && target.end === total ? cloud.scrollHeight : 0;
  }

  function add(event: SubmitEvent) {
    event.preventDefault();
    if (!name || entryError || locked) return;
    draft.edit([...draft.names, name]);
    entry = query = '';
    order = 'original';
    void navigate({ end: draft.names.length });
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
        aria-pressed={duplicates}
        onclick={() => {
          order = duplicates ? 'original' : 'duplicates';
          void navigate();
        }}><Icon name="repeat" />Duplicates<ToggleRail checked={duplicates} /></button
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
  <div
    class="cloud"
    class:measuring={measuredEnd === undefined}
    bind:this={cloud}
    bind:contentRect={viewport}
  >
    {#each rows as index, i (index)}
      {@const name = draft.names[index]!}
      {@const repeats = draft.index.positions.get(name)!.length}
      <button
        class="chip"
        style:order={backwards ? -i : undefined}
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
            : duplicates
              ? 'No repeated names.'
              : 'No names yet.'}</span
      >
    {/each}
  </div>
  <div class="status">
    <span aria-live="polite">
      {#if selected.size}
        <strong>{selected.size} selected</strong>
        <span class="counter" data-max="· {selected.size} hidden"
          >{hidden ? '· ' + hidden + ' hidden' : ''}</span
        >
      {:else if located !== undefined && match && draft.spans[located]}
        Line {draft.spans[located].line}
        {#if match.length > 1}
          · Match {match.indexOf(located) + 1} of {match.length}{/if}
      {:else if search || duplicates}
        {total} {total === 1 ? 'match' : 'matches'}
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
    {#if start || end < total}
      <div class="pager action-group">
        <span class="counter" data-max="{total}–{total} / {total}" aria-live="polite"
          >{start + 1}–{end} / {total}</span
        >
        <button
          aria-label="Previous page"
          disabled={!start}
          onclick={() => navigate({ end: start })}><Icon name="arrow-left" /></button
        >
        <button
          aria-label="Next page"
          disabled={end >= total}
          onclick={() => navigate({ start: end })}><Icon name="arrow-right" /></button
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
  .status > span {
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
    background: var(--rail-surface, transparent);
    font-size: 0.8rem;
  }
  .tools > * + *,
  .tools form button {
    border-left: var(--rule);
  }
  form {
    flex: 1.25;
  }
  .tools form button {
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
  }
  .tools button:not([aria-pressed]):hover:enabled {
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
    align-content: flex-start;
    flex-wrap: wrap;
    gap: 7px;
    padding: 15px;
    flex: 1;
    overflow: auto;
    min-height: 0;
  }
  .measuring {
    overflow: hidden;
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
  .status > span,
  .pager span {
    align-items: center;
    padding: 6px 11px;
  }
  .status > span {
    gap: 6px;
    margin-right: auto;
  }
  /* Changing the counts must not wrap the footer and invalidate the page just measured. */
  .counter {
    display: grid;
    align-content: center;
    font-variant-numeric: tabular-nums;
    text-align: right;
  }
  .counter::before {
    content: attr(data-max);
    visibility: hidden;
    height: 0;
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
