<script lang="ts">
  import { untrack } from 'svelte';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import Item from './Item.svelte';
  import { kinds, title, type State } from './model';
  let {
    snapshot,
    index,
    open,
    onclose,
  }: {
    snapshot: State;
    index: number | null;
    open: (i: number | null) => void;
    onclose: () => void;
  } = $props();
  const size = 12;
  let query = $state('');
  let page = $state(untrack(() => Math.floor((index ?? 0) / size)));
  const entries = $derived(
    snapshot.book.mutations.map((entry, i) => ({ entry, i, name: title(entry) })),
  );
  const needle = $derived(query.trim().toLowerCase());
  const matches = $derived(
    needle
      ? entries.filter(({ entry, name }) =>
          [
            name,
            entry.id,
            kinds[entry.kind],
            entry.kind === 'remove' ? null : entry.output.item,
          ].some((text) => text?.toLowerCase().includes(needle)),
        )
      : entries,
  );
  const start = $derived(page * size);
</script>

<Dialog title="Recipe book" {onclose} flush>
  {#snippet headerActions()}
    {#if snapshot.can_edit}<button onclick={() => open(null)}><Icon name="plus" />New recipe</button
      >{/if}
  {/snippet}
  <input
    type="search"
    aria-label="Search recipes"
    placeholder="Search recipes…"
    bind:value={query}
    oninput={() => (page = 0)}
  />
  {#each matches.slice(start, start + size) as { entry, i, name } (i)}
    <button class="row" class:current={i === index} onclick={() => open(i)}>
      <span class="thumb">
        {#if entry.kind === 'remove'}<Icon name="disabled" />{:else}<Item
            cell={{ kind: 'item', id: entry.output.item }}
          />{/if}
      </span>
      <span><b>{name}</b><code>{entry.id ?? 'No managed ID'}</code></span>
      <small>{kinds[entry.kind]}</small><Icon name="right" />
    </button>
  {:else}
    <p>{entries.length ? 'No matching recipes.' : 'No saved recipes.'}</p>
  {/each}
  {#snippet footer()}
    <footer>
      <small
        >{[
          ...snapshot.addons,
          ...(snapshot.unification_mode === 'expected_present' ? ['Almost Unified'] : []),
        ].join(' · ')}</small
      >
      <span>{matches.length} {matches.length === 1 ? 'entry' : 'entries'}</span>
      <button aria-label="Previous recipes" disabled={!page} onclick={() => page--}
        ><Icon name="arrow-left" /></button
      >
      <button
        aria-label="Next recipes"
        disabled={start + size >= matches.length}
        onclick={() => page++}><Icon name="arrow-right" /></button
      >
    </footer>
  {/snippet}
</Dialog>

<style>
  .row {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto auto;
    align-items: center;
    text-align: left;
    white-space: normal;
    border-width: 0 0 1px;
    width: 100%;
    padding: 8px 10px;
    background: var(--mod-card);
  }
  .row.current {
    background: var(--mod-accent-wash);
    box-shadow: inset 2px 0 var(--mod-accent);
  }
  .row small {
    max-width: 6rem;
    text-align: right;
  }
  code {
    display: block;
    font-weight: 400;
    font-size: 0.7rem;
    color: var(--mod-muted);
  }
  p {
    padding: 12px;
  }
  footer {
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
    padding-left: 10px;
    border-top: 1px solid var(--mod-border);
    font-size: 0.75rem;
  }
  footer small {
    flex: 1;
  }
</style>
