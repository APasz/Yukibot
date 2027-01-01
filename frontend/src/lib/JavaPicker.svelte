<script lang="ts">
  import type { JavaMajor } from './installer';

  let {
    versions,
    value = $bindable(),
    disabled = false,
  }: {
    versions: readonly JavaMajor[];
    value: JavaMajor | null | undefined;
    disabled?: boolean;
  } = $props();
  const id = $props.id();
  const recommended = $derived(versions[0]);
  const warning = $derived(value != null && value !== recommended);
</script>

<div class="field-cell">
  <label class="field-label" for={id}>Java version</label>
  <select
    {id}
    {disabled}
    bind:value={() => value ?? recommended, (major) => (value = major)}
    aria-describedby={warning ? `${id}-warning` : undefined}
  >
    {#each versions as major}
      <option value={major}>Java {major}{major === recommended ? ' (recommended)' : ''}</option>
    {/each}
  </select>
  {#if warning}
    <span id={`${id}-warning`} role="status">
      Mojang recommends Java {recommended}. Check that the server, loader and mods support Java {value}.
    </span>
  {/if}
</div>

<style>
  div {
    display: grid;
    gap: 6px;
    min-width: 0;
  }
  select {
    width: 100%;
    font-weight: 600;
  }
  span {
    color: var(--mod-warning);
    line-height: 1.4;
  }
</style>
