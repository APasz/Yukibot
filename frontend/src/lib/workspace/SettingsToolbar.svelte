<script lang="ts">
  import type { Snippet } from 'svelte';
  import Icon from '../Icon.svelte';

  let {
    search,
    onsearch,
    groups,
    group = $bindable(),
    resetPage,
    sourcesFilter,
    children,
  }: {
    search: string;
    onsearch: (value: string) => void;
    groups: ReadonlyMap<string, unknown>;
    group: string | null;
    resetPage: () => void;
    sourcesFilter?: Snippet;
    children: Snippet;
  } = $props();
</script>

<div class="panel toolbar">
  <label class="search">
    <Icon name="search" />
    <input
      type="search"
      aria-label="Search settings"
      placeholder="Search settings or keys"
      value={search}
      oninput={(e) => onsearch(e.currentTarget.value)}
    />
  </label>
  {@render sourcesFilter?.()}
  {#if groups.size > 1}
    <select aria-label="Settings group" bind:value={group} onchange={resetPage}>
      <option value={null}>All groups</option>
      {#each groups.keys() as name}<option>{name}</option>{/each}
    </select>
  {/if}
  {@render children()}
</div>

<style>
  .toolbar {
    --focus-outline-offset: -2px;
    container-type: inline-size;
    display: flex;
    flex-wrap: wrap;
    background: var(--mod-border);
    padding: 0;
    gap: 1px;
  }
  .toolbar > :global(*) {
    flex: 1 1 8rem;
  }
  .toolbar .search {
    display: flex;
    flex: 5 1 16rem;
    align-items: center;
    padding-left: 12px;
    color: var(--mod-muted);
    background: var(--mod-card);
  }
  .toolbar :global(:is(select, input, button)) {
    scroll-margin-block: var(--panel-scroll-margin) 100px;
    width: 0;
    min-width: 0;
    background: var(--mod-card);
    border: 0;
  }
  .toolbar input {
    flex: 1;
  }
  @container (width > 640px) {
    .toolbar:has(:global(button)) > :global(select) {
      flex-basis: max-content;
    }
  }
  @container (max-width: 640px) {
    .toolbar .search {
      flex-basis: 100%;
    }
    .toolbar > :global(*) {
      flex-basis: calc(50% - 1px);
    }
    .toolbar > :global(select) {
      padding-inline: 5px;
    }
    .toolbar:not(:has(:global(button))) > :global(select) {
      flex-basis: 30%;
      font-size: 0.78rem;
    }
  }
  @container (width < 20rem) {
    .toolbar > :global(select) {
      font-size: 0.78rem;
    }
  }
  @container (width < 60rem) {
    .toolbar:has(:global(button)) .search {
      order: -2;
      flex-basis: calc(100% - var(--control-height) - 1px);
    }
    .toolbar :global(button) {
      order: -1;
      flex: 0 0 var(--control-height);
      padding: 0;
    }
    .toolbar :global(button span) {
      display: none;
    }
  }
</style>
