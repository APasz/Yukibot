<script lang="ts">
  import { onDestroy, untrack } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import { api } from '../../api';
  import { bytes } from '../../metrics';
  import Icon from '../../Icon.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { modsPath, type InstancePath } from '../api';
  import type { Catalogue, Schema } from './catalogue';
  import { result, type Run } from './requests';

  let { path, catalogue, run }: { path: InstancePath; catalogue: Catalogue; run: Run } = $props();
  const inspect = untrack(() => catalogue.inspect_uploads);
  let disposed = false;
  let files = $state<FileList>();
  let placement = $state<Schema['ModPlacement']>('server_enabled');
  let preview = $state.raw<Schema['NodeModUploadPreview']>();
  const picked = new SvelteSet<string>();
  const total = $derived(Array.from(files ?? []).reduce((n, file) => n + file.size, 0));

  function submit() {
    if (!files?.length) return;
    const uploads = Array.from(files);
    void run(
      async () => {
        const response = result(
          await api.POST(`${modsPath}/upload`, {
            params: { path, query: { inspect, placement } },
            body: { upload: uploads.map((file) => file.name) },
            bodySerializer: () => {
              const form = new FormData();
              for (const file of uploads) form.append('upload', file);
              return form;
            },
          }),
        );
        if ('message' in response) return response.message;
        if (disposed) return discard(response.upload_id);
        preview = response;
        for (const part of response.components) {
          if (part.status === 'new' || part.status === 'update') picked.add(part.name);
        }
        if (response.components.length === 1 && response.components[0]?.status === 'new') {
          return install(response);
        }
      },
      { pending: () => !!preview },
    );
  }

  function previewGone(response: Response) {
    return response.status === 404 || response.status === 410;
  }

  async function install(staged: Schema['NodeModUploadPreview']) {
    const selected = staged.components.filter((part) => picked.has(part.name));
    const reply = await api.POST(`${modsPath}/upload/{upload_id}/apply`, {
      params: { path: { ...path, upload_id: staged.upload_id } },
      body: {
        names: selected.map((part) => part.name),
        replace_names: selected.filter((part) => part.status !== 'new').map((part) => part.name),
      },
    });
    if (reply.response.ok || previewGone(reply.response)) {
      preview = undefined;
      picked.clear();
    }
    return result(reply).message;
  }

  async function discard(upload_id: string) {
    const reply = await api.POST(`${modsPath}/upload/{upload_id}/discard`, {
      params: { path: { ...path, upload_id } },
    });
    if (!previewGone(reply.response)) result(reply);
  }

  onDestroy(() => {
    disposed = true;
    if (preview)
      void discard(preview.upload_id).catch((cause) =>
        console.warn('Upload will expire on the node.', cause),
      );
  });
</script>

{#if preview}
  {@const staged = preview}
  <p>
    Review components before {new Date(staged.expires_at).toLocaleTimeString()}. New mods and
    version changes are preselected. Installing replaces the selected existing mods.
  </p>
  {#each staged.components as part (part.name)}
    <label class="selection-row">
      <input
        type="checkbox"
        disabled={part.status === 'protected'}
        checked={picked.has(part.name)}
        onchange={(event) =>
          event.currentTarget.checked ? picked.add(part.name) : picked.delete(part.name)}
      />
      <SelectionLabel text={part.name}>
        <span class="muted"
          >{part.status} · {bytes(part.size_bytes)}
          {part.installed_version ? ' · ' + part.installed_version + ' → ' : ' '}{part.version ??
            ''}</span
        >
      </SelectionLabel>
    </label>
  {/each}
  <div class="action-group">
    <button
      onclick={() =>
        run(
          async () => {
            await discard(staged.upload_id);
            preview = undefined;
          },
          { refresh: false },
        )}>Discard</button
    >
    <button class="primary" disabled={!picked.size} onclick={() => run(() => install(staged))}
      >Install selected ({picked.size})</button
    >
  </div>
{:else if catalogue.upload_limits}
  {@const limits = catalogue.upload_limits}
  <label>Mod files<input type="file" multiple bind:files /></label>
  {#if catalogue.capabilities.supports_client_only}
    <label
      >Install for
      <select bind:value={placement}>
        <option value="server_enabled">Server</option><option value="client_only"
          >Client only</option
        >
      </select>
    </label>
  {/if}
  <p>
    {bytes(total)} of {bytes(limits.max_bytes)} upload limit
    {#if inspect}
      · {bytes(limits.max_extracted_bytes)} extracted · {bytes(limits.max_file_bytes)} per extracted file
    {/if}
  </p>
  {#if inspect}<p>
      Single new mods install immediately. Review bundles and replacements before installation.
    </p>{/if}
  <button class="primary" disabled={!files?.length || total > limits.max_bytes} onclick={submit}>
    <Icon name="upload" />{inspect ? 'Upload' : 'Upload & install'}
  </button>
{/if}

<style>
  p,
  label {
    padding: 12px;
    margin: 0;
    font-size: 0.8rem;
  }
  .selection-row {
    border-top: 1px solid var(--mod-border);
  }
  button.primary {
    width: 100%;
  }
  .action-group button {
    width: auto;
  }
</style>
