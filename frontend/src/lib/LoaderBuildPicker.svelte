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
  const toggleLabel = $derived.by(() => {
    if (catalog.prereleases.every(isPrerelease)) return 'Show prereleases';
    if (!catalog.stable.length) return 'Show other builds';
    return catalog.prereleases.some(isPrerelease)
      ? 'Show newer builds and prereleases'
      : 'Show newer builds';
  });
  let previews = $state(untrack(() => catalog.prereleases.includes(value)));

  function isPrerelease(version: string): boolean {
    return version.includes('-');
  }

  function previewLabel(version: string): string {
    if (isPrerelease(version)) return `${version} (prerelease)`;
    return catalog.stable.length ? `${version} (newer)` : version;
  }

  function showPreviews(visible: boolean) {
    previews = visible;
    if (!visible && catalog.prereleases.includes(value)) value = catalog.stable[0] ?? '';
  }
</script>

<label class="field-cell">
  <span class="field-label">Loader version</span>
  <select bind:value>
    {#if !catalog.stable.length}<option value="" disabled>No recommended build</option>{/if}
    {#each catalog.stable as version, index}
      <option value={version}
        >{version}{catalog.loader === 'forge' && index === 0 ? ' (recommended)' : ''}</option
      >
    {/each}
    {#if previews}
      {#each catalog.prereleases as version}
        <option value={version}>{previewLabel(version)}</option>
      {/each}
    {/if}
  </select>
</label>
{#if catalog.prereleases.length}
  <label class="selection-row">
    <input type="checkbox" bind:checked={() => previews, showPreviews} />
    {toggleLabel}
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
