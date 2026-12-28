<script lang="ts">
  import { untrack } from 'svelte';
  import Icon from '../../Icon.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import type { MetadataNotices } from './metadataNotices';
  import type { InstancePath } from '../api';
  import { editableMetadata } from './metadata';
  import type { LauncherDraft } from './launcherDraft.svelte';
  import DeferredPanel from '../DeferredPanel.svelte';
  import PackPolicy from './PackPolicy.svelte';
  import {
    sameFields,
    override,
    properties,
    types,
    type Schema,
    type Row,
    type Edit,
    type Editor,
  } from './catalogue';

  let {
    path,
    notices,
    revision,
    reload,
    draft,
    row,
    mode,
    capabilities,
    formId,
    save,
  }: {
    path: InstancePath;
    notices: MetadataNotices;
    revision: string;
    reload: () => void;
    draft: LauncherDraft;
    row: Row;
    mode: Editor;
    capabilities: Schema['AppModCapabilities'];
    formId: string;
    save: (edit: Edit) => void;
  } = $props();

  const initial = untrack(() => row);
  const full = initial.actions.includes('update_properties');
  const original = initial.metadata_overrides;
  let name = $state(initial.friendly);
  let description = $state(initial.description ?? '');
  let reset = $state(false);
  let notes = $state(initial.notes ?? '');
  let required = $state(initial.client_required);
  let pages = $state(initial.mod_pages.map((page) => ({ ...page })));
  let type = $state(initial.mod_type);
  let block = $state(initial.download_block_reason);
  let pack = $state.raw(initial.client_pack);
  let origin = $state(original.origin ?? '');
  let version = $state(original.version ?? '');
  const providers = $derived(capabilities.launcher_metadata_providers);
  const launcher = $derived(providers.length > 0 && editableMetadata(row));
  let metadata = $state(false);

  const showPack = $derived(full && capabilities.supports_client_pack);
  const packChanged = $derived(showPack && !sameFields(pack, row.client_pack));
  const pagesChanged = $derived(
    !!draft.previewId ||
      pages.length !== row.mod_pages.length ||
      pages.some((page, i) => {
        const previous = row.mod_pages[i];
        return !previous || !sameFields(page, previous);
      }),
  );
  const edited = $derived(
    reset ||
      name !== initial.friendly ||
      description !== (initial.description ?? '') ||
      notes !== (initial.notes ?? '') ||
      required !== initial.client_required ||
      type !== initial.mod_type ||
      block !== initial.download_block_reason ||
      origin !== (original.origin ?? '') ||
      version !== (original.version ?? '') ||
      pagesChanged ||
      packChanged,
  );
  const allowedTypes = $derived(
    Object.entries(types).filter(
      ([key]) =>
        key !== 'builtin' &&
        key !== 'yukibot' &&
        (key !== 'client' || capabilities.supports_client_only),
    ),
  );
  const reasons = {
    artifact: 'Artifact',
    other: 'Not downloadable',
  } satisfies Record<
    Exclude<NonNullable<Row['download_block_reason']>, 'builtin' | 'server_only'>,
    string
  >;

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (draft.blocked) return;
    if (mode === 'notes') return save({ action: 'update_notes', notes: notes.trim() || null });
    if (mode === 'requirement')
      return save({ action: 'update_client_required', client_required: required });
    if (!full)
      return save({
        action: 'update_description',
        description: reset ? null : override(description, row.description, original.description),
      });
    const change = properties(row, name, description);
    if (reset) change.metadata_overrides.description = null;
    change.metadata_overrides.version = version.trim() || null;
    change.metadata_overrides.origin = origin.trim() || null;
    if (pagesChanged) change.mod_pages = pages;
    change.mod_type = type;
    change.download_block_reason = block;
    if (packChanged) change.client_pack = pack;
    if (draft.previewId) change.launcher_preview_id = draft.previewId;
    save(change);
  }
</script>

<form id={formId} onsubmit={submit} data-dialog-draft={edited}>
  {#if mode === 'notes'}
    <label
      >Notes
      <textarea rows="5" bind:value={notes} placeholder="Add a note…"></textarea>
    </label>
  {:else if mode === 'requirement'}
    <p>
      The server mounts this item through its collection. Choose whether players must also download
      it when they join.
    </p>
    <label class="selection-row">
      <input type="checkbox" bind:checked={required} />
      <SelectionLabel text="Required for players" />
    </label>
  {:else}
    {#if launcher}
      <div class="tabs" role="group" aria-label="Property sections">
        <button
          type="button"
          class:active={!metadata}
          aria-pressed={!metadata}
          disabled={draft.blocked}
          onclick={() => (metadata = false)}>Details</button
        >
        <button
          type="button"
          class:active={metadata}
          aria-pressed={metadata}
          onclick={(event) => {
            if (!metadata && !event.currentTarget.form?.reportValidity()) return;
            metadata = true;
          }}>Launcher metadata{draft.previewId ? ' •' : ''}</button
        >
      </div>
    {/if}
    {#if !metadata}
      {#if full}
        <label>Display name<input bind:value={name} placeholder="Use detected name" /></label>
        <div class="pair">
          {#if row.mod_type === 'yukibot'}
            <div class="fixed">Type <strong>{types[row.mod_type]}</strong></div>
          {:else}
            <label
              >Type
              <select bind:value={type}>
                {#each allowedTypes as [key, text]}<option value={key}>{text}</option>{/each}
              </select>
            </label>
          {/if}
          <label
            >Download
            <select bind:value={block}>
              <option value={null}>Allowed</option>
              {#each Object.entries(reasons) as [key, text]}<option value={key}>{text}</option
                >{/each}
            </select>
          </label>
        </div>
        {#if showPack}<PackPolicy
            canChangeInclusion={row.can_change_pack_inclusion}
            config={pack}
            update={(next) => (pack = next)}
          />{/if}
      {/if}
      <div class="description">
        <div class="caption">
          <label for={formId + '-description'}>Description</label>
          {#if original.description || row.description}
            <button
              type="button"
              disabled={reset || (!original.description && description === row.description)}
              onclick={() => {
                reset = true;
                description = original.description ? '' : (row.description ?? '');
              }}
            >
              <Icon name="undo" />Use detected
            </button>
          {/if}
        </div>
        <textarea
          id={formId + '-description'}
          rows="3"
          bind:value={description}
          oninput={() => (reset = false)}
          placeholder={reset
            ? 'Detected description will be restored on save'
            : 'Add a description…'}
        ></textarea>
      </div>
    {/if}
    {#if launcher}
      <DeferredPanel
        active={metadata}
        label="Launcher metadata"
        load={() => import('./LauncherMetadata.svelte')}
      >
        {#snippet children(LauncherMetadata)}
          <div hidden={!metadata}>
            <LauncherMetadata
              {notices}
              active={metadata}
              {path}
              {revision}
              id={row.id}
              {providers}
              {reload}
              bind:pages
              bind:type
              {draft}
            />
          </div>
        {/snippet}
      </DeferredPanel>
      {#if !metadata && draft.expired}
        <p class="notice warning" role="alert">
          Launcher preview expired. Open Launcher metadata to review again.
        </p>
      {/if}
    {/if}
    {#if full}
      <div class="caption">
        Page links
        <button
          type="button"
          disabled={draft.pending}
          onclick={() => pages.push({ name: '', url: '' })}><Icon name="plus" />Add link</button
        >
      </div>
      {#each pages as page (page)}
        <div class="link">
          <input
            disabled={draft.pending}
            required
            maxlength="80"
            aria-label="Page name"
            placeholder="Page name"
            bind:value={page.name}
          />
          <input
            disabled={draft.pending}
            required
            type="url"
            pattern="https://.+"
            aria-label="Page URL"
            placeholder="https://…"
            bind:value={page.url}
          />
          <button
            disabled={draft.pending}
            class="danger"
            type="button"
            aria-label={'Remove ' + (page.name || 'page link')}
            onclick={() => pages.splice(pages.indexOf(page), 1)}><Icon name="close" /></button
          >
        </div>
      {/each}
      {#if !metadata}
        <details>
          <summary>Additional metadata</summary>
          <div class="pair">
            <label
              >Version override<input
                bind:value={version}
                placeholder={row.version ?? 'Detected'}
              /></label
            >
            <label>Origin override<input bind:value={origin} placeholder={row.origin} /></label>
          </div>
        </details>
      {/if}
    {/if}
    <p>
      {full ? 'Name, description, links and classification are' : 'Descriptions are'} shared across instances
      of this game on this node.
    </p>
  {/if}
</form>

<style>
  .tabs {
    border: 0;
  }
  form {
    grid-template-columns: minmax(0, 1fr);
  }
  form,
  .pair,
  .link {
    display: grid;
    gap: 1px;
    background: var(--mod-border);
    min-width: 0;
  }
  form > * {
    background: var(--mod-card);
  }
  .pair,
  .link {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    background: var(--mod-border);
  }
  .link {
    grid-template-columns: minmax(114px, 25%) minmax(0, 1fr) var(--control-height);
  }
  .link button {
    padding: 0;
  }
  .caption,
  .fixed,
  p,
  summary,
  label {
    font-size: 0.76rem;
    padding: 9px 12px;
    color: var(--mod-muted);
    background: var(--mod-card);
  }
  .caption {
    margin: 0;
    padding-block: 0;
    padding-right: 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-weight: 600;
    min-height: 38px;
  }
  .caption label {
    padding: 0;
  }
  .caption button {
    background: transparent;
    color: var(--mod-accent-text);
  }
  .fixed {
    display: grid;
    gap: 6px;
  }
  strong,
  summary {
    color: var(--mod-text);
  }
  summary {
    cursor: pointer;
  }
  button,
  .link input,
  textarea {
    border: 0;
    background: var(--mod-card-2);
    outline-offset: -2px;
  }
  textarea {
    resize: vertical;
    line-height: 1.5;
  }
  @media (max-width: 600px) {
    .pair {
      grid-template-columns: 1fr;
    }
    .link {
      grid-template-columns: minmax(0, 1fr) var(--control-height);
    }
    .link button {
      grid-column: 2;
      grid-row: 1 / 3;
    }
    input,
    textarea {
      font-size: 1rem;
    }
  }
</style>
