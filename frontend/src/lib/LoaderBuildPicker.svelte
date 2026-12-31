<script lang="ts">
  import { untrack } from 'svelte';
  import type { LoaderCatalog } from './installer';

  let {
    catalog,
    value = $bindable(),
  }: {
    catalog: LoaderCatalog;
    value: string;
  } = $props();
  const forge = $derived(catalog.loader === 'forge');
  let previews = $state(untrack(() => catalog.prereleases.includes(value)));

  function showPreviews(visible: boolean) {
    previews = visible;
    if (!visible && catalog.prereleases.includes(value)) value = catalog.stable[0] ?? '';
  }
</script>

<label class="field-cell">
  <span class="field-label">Loader version</span>
  <select bind:value>
    {#if !catalog.stable.length}<option value="" disabled>No stable builds</option>{/if}
    {#each catalog.stable as version, index}
      <option value={version}>{version}{forge && index === 0 ? ' (recommended)' : ''}</option>
    {/each}
    {#if previews}
      {#each catalog.prereleases as version}
        <option value={version}
          >{version} {forge && !version.includes('-') ? '(newer)' : '(prerelease)'}</option
        >
      {/each}
    {/if}
  </select>
</label>
{#if catalog.prereleases.length}
  <label class="selection-row">
    <input type="checkbox" bind:checked={() => previews, showPreviews} />
    {forge ? 'Show newer builds and prereleases' : 'Show prereleases'}
  </label>
{/if}

<style>
  select {
    font-weight: 600;
  }
  option:disabled {
    color: var(--mod-muted);
  }
</style>
