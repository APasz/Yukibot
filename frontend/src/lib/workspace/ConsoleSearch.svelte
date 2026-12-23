<script lang="ts">
  import Icon from '../Icon.svelte';

  let {
    value = $bindable(),
    label,
    placeholder,
    count,
    input = $bindable(),
    onkeydown,
  }: {
    value: string;
    label: string;
    placeholder: string;
    count?: number;
    input?: HTMLInputElement;
    onkeydown?: (event: KeyboardEvent) => void;
  } = $props();
</script>

<div class="search">
  <Icon name="search" />
  <input
    type="search"
    bind:this={input}
    {onkeydown}
    aria-label={label}
    {placeholder}
    bind:value
    autocomplete="off"
    spellcheck="false"
  />
  {#if value}
    {#if count !== undefined}
      <span class="count" role="status">{count}<span class="sr-only"> matching entries</span></span>
    {/if}
    <button
      aria-label="Clear search"
      title="Clear search"
      onclick={() => {
        value = '';
        input?.focus();
      }}><Icon name="close" /></button
    >
  {/if}
</div>

<style>
  .search {
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 8px;
    padding-inline-start: 12px;
    background: var(--mod-card);
    color: var(--mod-muted);
    container-type: inline-size;
  }
  .search:focus-within {
    outline: 2px solid var(--mod-accent);
    outline-offset: -2px;
    color: var(--mod-accent-text);
  }
  input {
    min-width: 0;
    flex: 1;
    border: 0;
    background: transparent;
    outline: none;
    padding-inline: 0 4px;
  }
  input::placeholder {
    color: var(--mod-muted);
  }
  input::-webkit-search-cancel-button {
    appearance: none;
  }
  button {
    border: 0;
    background: transparent;
    align-self: stretch;
    min-width: var(--control-height);
    padding: 0;
    outline-offset: -3px;
  }
  .count {
    font-size: 0.75rem;
    font-variant-numeric: tabular-nums;
  }
  @container (width < 10rem) {
    .count {
      display: none;
    }
  }
</style>
