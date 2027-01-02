<script lang="ts">
  import { usePortalClock } from '../../portal-clock';
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { onDestroy } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import { api, errorMessage } from '../../api';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { bytes } from '../../metrics';
  import { savesPath } from '../api';
  import { multipartUpload, previewGone, result } from '../requests';
  import {
    fullName,
    type DialogProps,
    type Destination,
    type Preview,
    type Run,
  } from './catalogue';
  import { canReuseTerrain, instructions, reviewImport } from './imports';

  const clock = usePortalClock();
  let {
    path,
    catalogue,
    run,
    blocked,
    writing,
    feedback,
    refreshing,
    close,
    refresh,
  }: DialogProps & {
    run: Run;
    refresh: () => void;
    refreshing: boolean;
  } = $props();

  const listId = $props.id();
  const controller = new AbortController();
  const confirmed = new SvelteSet<string>();
  const policy = $derived(catalogue.policy);
  let files = $state<FileList>();
  let inspecting = $state(false);
  let inspectionError = $state('');
  let applying: Promise<void> | undefined;
  let preview = $state.raw<Preview>();
  let destination = $state<Destination>();
  let expired = $state(false);
  const uploads = $derived(Array.from(files ?? []));
  const total = $derived(uploads.reduce((n, file) => n + file.size, 0));
  const fileIssue = $derived.by(() => {
    if (!uploads.length) return;
    const { filenames, extensions } = policy;
    if (
      uploads.length !== (filenames.length || 1) ||
      filenames.some((name) => !uploads.some((file) => file.name === name))
    )
      return 'Select all required files together.';
    if (uploads.some((file) => !file.size)) return 'Save files cannot be empty.';
    if (total > catalogue.max_upload_bytes) return 'The selected files exceed the upload limit.';
    if (uploads.some((file) => !extensions.some((ext) => file.name.toLowerCase().endsWith(ext))))
      return 'Choose a file ending in ' + extensions.join(' or ') + '.';
  });
  const canInspect = $derived(
    !inspecting && !blocked && catalogue.upload_allowed && uploads.length > 0 && !fileIssue,
  );
  const review = $derived(
    preview && destination && reviewImport(catalogue.rows, preview, destination),
  );
  const stale = $derived(preview && preview.revision !== catalogue.revision);
  const reuseRequired = $derived(preview && canReuseTerrain(preview));
  const ready = $derived.by(() => {
    if (blocked || !catalogue.upload_allowed || expired || stale || !review || review.conflict)
      return false;
    if (reuseRequired && destination?.kind === 'terrain' && !destination.reuse_terrain)
      return false;
    return review.replacements.every((row) => confirmed.has(row.id));
  });

  $effect(() => {
    if (!preview) return;
    const timeout = setTimeout(() => (expired = true), Date.parse(preview.expires_at) - Date.now());
    return () => clearTimeout(timeout);
  });

  async function inspect() {
    if (!canInspect) return;
    inspecting = true;
    inspectionError = '';
    try {
      const staged = result(
        await api.POST(`${savesPath}/upload`, {
          params: { path },
          ...multipartUpload(uploads),
          signal: controller.signal,
        }),
      );
      if (controller.signal.aborted) return discard(staged.upload_id);
      preview = staged;
      destination = { ...staged.suggested };
      if (staged.revision !== catalogue.revision) refresh();
    } catch (cause) {
      if (!controller.signal.aborted) inspectionError = errorMessage(cause);
    } finally {
      inspecting = false;
    }
  }

  function apply(event: SubmitEvent) {
    event.preventDefault();
    if (!ready || !preview || !destination || !review) return;
    const { revision, upload_id } = preview;
    const body = { revision, destination, replace_ids: review.replacements.map((row) => row.id) };
    applying = run('apply', async () => {
      const reply = await api.POST(`${savesPath}/upload/{upload_id}/apply`, {
        params: { path: { ...path, upload_id } },
        body,
      });
      if (reply.response.ok || previewGone(reply.response) || reply.response.status === 412)
        preview = undefined;
      return result(reply);
    });
  }

  async function discard(upload_id: string) {
    try {
      const reply = await api.POST(`${savesPath}/upload/{upload_id}/discard`, {
        params: { path: { ...path, upload_id } },
      });
      if (!previewGone(reply.response)) result(reply);
    } catch (cause) {
      console.warn('Save preview will expire on the node.', cause);
    }
  }

  onDestroy(async () => {
    controller.abort();
    // Navigation during apply defers cleanup until the node releases the preview.
    await applying;
    if (preview) await discard(preview.upload_id);
  });
</script>

<Dialog title={preview ? 'Review upload' : 'Upload saves'} busy={writing} onclose={close} flush>
  {#if !catalogue.upload_allowed}
    <p class="notice warning" role="alert">
      {catalogue.upload_disabled ?? 'You no longer have permission to upload saves.'}
    </p>
  {/if}
  {#if preview && destination && review}
    <form onsubmit={apply} data-dialog-draft="true">
      <p>
        <strong>{preview.filenames.join(' · ')}</strong><br />
        Review before {clock().timeWithSeconds(preview.expires_at)}.
      </p>
      {#if expired}
        <p class="notice warning">This preview expired. Upload the files again.</p>
      {:else if stale}
        {#if refreshing}
          <p class="notice" role="status">Checking the catalogue…</p>
        {:else if !blocked}
          <p class="notice warning">Saves changed after inspection. Upload the files again.</p>
        {/if}
      {:else}
        {#if destination.kind === 'world'}
          <label
            >World folder
            <input
              required
              list={listId}
              bind:value={destination.folder}
              oninput={() => confirmed.clear()}
              disabled={writing}
            />
            <datalist id={listId}>
              {#each catalogue.rows as row (row.id)}<option value={row.name}></option>{/each}
            </datalist>
          </label>
        {:else if destination.kind === 'terrain' && preview.suggested.kind === 'terrain'}
          <p>
            {preview.includes_save
              ? preview.includes_terrain
                ? 'Save data and generated terrain'
                : 'Save data only'
              : 'Generated terrain only'}
          </p>
          <label
            >World
            <input
              required
              bind:value={destination.world}
              readonly={!!preview.suggested.world}
              disabled={writing}
            />
          </label>
          {#if preview.includes_save}
            <label
              >Save name<input required bind:value={destination.save} disabled={writing} /></label
            >
          {/if}
          {#if reuseRequired}
            <label class="selection-row">
              <input
                type="checkbox"
                required
                bind:checked={destination.reuse_terrain}
                disabled={writing}
              />
              <SelectionLabel text="Reuse matching terrain" />
            </label>
          {/if}
        {/if}
        {#if review.conflict}<p class="notice warning">{review.conflict}</p>{/if}
        {#if review.replacements.length}
          <p class="notice warning">
            Replacement is permanent. Confirm each existing file or world.
          </p>
          {#each review.replacements as row (row.id)}
            <label class="selection-row">
              <input
                type="checkbox"
                required
                checked={confirmed.has(row.id)}
                disabled={writing}
                onchange={(event) =>
                  event.currentTarget.checked ? confirmed.add(row.id) : confirmed.delete(row.id)}
              />
              <SelectionLabel text={'Replace ' + fullName(row)}>
                <span class="muted"
                  >{clock().dateTime(row.modified_at)}{row.configured ? ' · Next start' : ''}</span
                >
              </SelectionLabel>
            </label>
          {/each}
        {/if}
      {/if}
      {@render feedback()}
      <div class="action-group">
        <button type="button" disabled={writing} onclick={close}>Discard</button>
        <button
          class:danger={!!review.replacements.length}
          class:primary={!review.replacements.length}
          disabled={!ready}
        >
          <Icon name={writing ? 'spinner' : 'check'} />Apply upload
        </button>
      </div>
    </form>
  {:else}
    <p>{instructions(policy)}</p>
    <label
      >Save files
      <input
        type="file"
        data-dialog-draft={!!files?.length || inspecting}
        multiple={policy.filenames.length > 1}
        accept={policy.extensions.join(',')}
        bind:files
        disabled={inspecting}
        onchange={() => (inspectionError = '')}
      />
    </label>
    <p class="notice" class:error={!!fileIssue} aria-live="polite">
      {bytes(total)} of {bytes(catalogue.max_upload_bytes)} upload limit
      {#if policy.extensions.includes('.zip')}
        · {bytes(catalogue.max_extracted_bytes)} extracted{/if}
    </p>
    {@render feedback()}
    {#if fileIssue || inspectionError}<ErrorToast
        title="Save upload"
        message={fileIssue || inspectionError}
      />{/if}
    <div class="action-group">
      <button class="primary" disabled={!canInspect} onclick={inspect}
        ><Icon name={inspecting ? 'spinner' : 'upload'} />{inspecting
          ? 'Inspecting…'
          : inspectionError
            ? 'Retry upload'
            : 'Upload for review'}</button
      >
    </div>
  {/if}
</Dialog>

<style>
  p,
  label {
    margin: 0;
    padding: 12px var(--panel-padding);
    font-size: 0.8125rem;
    overflow-wrap: anywhere;
  }
  label,
  .action-group {
    border: 0;
    border-top: 1px solid var(--mod-border);
  }
  input[readonly] {
    color: var(--mod-muted);
  }
</style>
