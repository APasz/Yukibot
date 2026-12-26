<script lang="ts">
  import { api } from '../../api';
  import { resource } from '../../resource.svelte';
  import Icon from '../../Icon.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { modsPath, type InstancePath } from '../api';
  import type { Catalogue, Schema } from './catalogue';
  import { result } from '../requests';

  let { path, catalogue }: { path: InstancePath; catalogue: Catalogue } = $props();
  const formats = {
    plaintext: 'Plain text',
    discord: 'Discord',
    json: 'JSON',
    jsonl: 'JSON Lines',
    markdown_gfm: 'GitHub Markdown',
    markdown_commonmark: 'CommonMark',
    csv: 'CSV',
  } satisfies Record<Schema['ModWebModlistFormat'], string>;
  const flags = {
    include_version: 'Versions',
    include_filename: 'Filenames',
    include_disabled: 'Disabled mods',
    include_builtin: 'Built-in mods',
    include_client: 'Client-only mods',
  };
  const options = $state({
    include_version: true,
    include_filename: false,
    include_disabled: false,
    include_builtin: false,
    include_client: true,
  });
  const available = $derived({
    include_version: catalogue.mods.some((row) => row.version),
    include_filename: true,
    include_disabled: catalogue.mods.some((row) => row.placement === 'server_disabled'),
    include_builtin: catalogue.mods.some((row) => row.mod_type === 'builtin'),
    include_client: catalogue.mods.some((row) => row.placement === 'client_only'),
  });
  let format = $state<Schema['ModWebModlistFormat']>('plaintext');
  let status = $state('');
  const listing = resource(
    'mod list',
    () => true,
    async (signal) => {
      status = '';
      return result(
        await api.GET(`${modsPath}/list`, {
          params: {
            path,
            query: {
              ...options,
              output_format: format,
              include_version: available.include_version && options.include_version,
            },
          },
          signal,
        }),
      );
    },
  );
  async function copy() {
    try {
      await navigator.clipboard.writeText(listing.data ?? '');
      status = 'Copied';
    } catch {
      status = 'Select the list and copy it manually.';
    }
  }
</script>

<label
  >Format<select bind:value={format}>
    {#each Object.entries(formats) as [key, label]}<option value={key}>{label}</option>{/each}
  </select></label
>
<div class="choices">
  {#each Object.keys(flags) as key}
    {@const flag = key as keyof typeof flags}
    {#if available[flag]}
      <label class="selection-row">
        <input type="checkbox" bind:checked={options[flag]} /><SelectionLabel text={flags[flag]} />
      </label>
    {/if}
  {/each}
</div>
<textarea
  rows="12"
  aria-label="Mod list"
  readonly
  value={listing.loading
    ? 'Loading…'
    : listing.failed
      ? 'Could not load the mod list.'
      : (listing.data ?? '')}
></textarea>
<button class="primary" onclick={copy} disabled={!listing.data || listing.failed || listing.loading}
  ><Icon name="copy" />{status || 'Copy list'}</button
>

<style>
  label {
    padding: 10px 12px;
  }
  .choices {
    display: flex;
    flex-wrap: wrap;
    gap: 1px;
    background: var(--mod-border);
  }
  .choices label {
    flex: auto;
  }
  button {
    width: 100%;
    white-space: normal;
  }
  textarea {
    font-family: monospace;
    line-height: 1.45;
  }
  textarea:focus {
    border-color: var(--mod-accent-border);
    outline: none;
  }
</style>
