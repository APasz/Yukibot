<script lang="ts">
  import { minimumPageSize, pageSizeOptions, type AppSettingsPageSize } from '../user-settings';
  import type { Snippet } from 'svelte';
  import Icon from '../Icon.svelte';

  let {
    total,
    start,
    limit,
    pageSize = $bindable(),
    onpage,
    children,
  }: {
    total: number;
    start: number;
    limit: number;
    pageSize: AppSettingsPageSize;
    onpage: (index: number) => void;
    children?: Snippet;
  } = $props();

  function resize(size: AppSettingsPageSize) {
    const first = start;
    pageSize = size;
    onpage(first);
  }
</script>

{#if total}
  <div class="pages">
    <span aria-live="polite">{start + 1}–{Math.min(start + limit, total)} of {total}</span>
    {@render children?.()}
    {#if total > minimumPageSize}
      <select aria-label="Rows per page" bind:value={() => pageSize, resize}>
        {#each pageSizeOptions as { size, label }}
          <option value={size}>{label}</option>
        {/each}
      </select>
    {/if}
    {#if total > limit}
      <button
        type="button"
        aria-label="Previous page"
        disabled={!start}
        onclick={() => onpage(start - limit)}><Icon name="arrow-left" /></button
      >
      <button
        type="button"
        aria-label="Next page"
        disabled={start + limit >= total}
        onclick={() => onpage(start + limit)}><Icon name="arrow-right" /></button
      >
    {/if}
  </div>
{/if}

<style>
  .pages {
    --focus-outline-offset: -2px;
    align-items: center;
    background: var(--mod-card-2);
    color: var(--mod-muted);
    font-size: 0.76rem;
    display: flex;
    flex-wrap: wrap;
    border-top: 1px solid var(--mod-border);
  }
  .pages span {
    margin-right: auto;
    padding: 6px 10px;
  }
  .pages :is(button, select) {
    background: transparent;
    color: var(--mod-muted);
    font-size: inherit;
    border: 0;
    width: auto;
  }
  .pages button {
    width: var(--control-height);
    padding: 0;
  }
</style>
