<script lang="ts">
  import FieldError from '../../FieldError.svelte';
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { untrack } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import { api, ApiError, errorMessage } from '../../api';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import { notificationsFor, truncateMessage } from '../../notifications';
  import { resource } from '../../resource.svelte';
  import { configsPath, type InstancePath } from '../api';
  import DeferredPanel from '../DeferredPanel.svelte';
  import { result } from '../requests';
  import {
    checkPath,
    existing,
    indexCatalogue,
    newFile,
    type FileAction,
    type FileRef,
    type Root,
    type ModSettings,
  } from './catalogue';
  import { Draft } from './draft.svelte';
  import { editorPreferences } from './preferences.svelte';
  import Catalogue from './Catalogue.svelte';
  import Binary from './Binary.svelte';

  let {
    path,
    active,
    unavailable,
    userId,
    writeBlock,
    writing = $bindable(false),
  }: {
    path: InstancePath;
    active: boolean;
    unavailable: boolean;
    userId: string;
    writeBlock?: string;
    writing?: boolean;
  } = $props();

  type Step = 'files' | 'edit' | 'review' | 'binary';
  type DialogKind = 'create' | FileAction;
  const createForm = $props.id();
  const center = untrack(() => notificationsFor(userId));
  const preferences = untrack(() => editorPreferences(userId));
  const drafts = new SvelteMap<string, Draft>();
  let selected = $state.raw<FileRef>();
  let step = $state<Step>('files');
  let dialog = $state<DialogKind>();
  let error = $state('');
  let focused = $state(false);
  let createRoot = $state('');
  let filename = $state('');
  let initial = true;
  let refreshVersion = $state(0);

  const listing = resource(
    'configs',
    () => active && !unavailable,
    async (signal) => {
      // Another tab can finish writing these files after Configs has reopened.
      void writeBlock;
      void refreshVersion;
      const response = await api.GET(`${configsPath}/catalogue`, { params: { path }, signal });
      signal.throwIfAborted();
      if ([401, 403, 404].includes(response.response.status)) {
        drafts.clear();
        selected = undefined;
        filesView();
      }
      const index = indexCatalogue(result(response));
      for (const [key, draft] of drafts) {
        const entry = draft.file.entry;
        if (
          !index.roots.has(draft.file.rootId) ||
          (entry && !index.entries.get(entry.id)?.actions.includes('read') && !draft.pending)
        )
          drafts.delete(key);
      }
      if (
        selected &&
        !drafts.has(selected.key) &&
        (!selected.entry || !index.entries.get(selected.entry.id)?.actions.includes('read'))
      ) {
        selected = undefined;
        filesView();
      }
      if (step === 'binary' && !index.catalogue.can_manage_mod_settings) filesView();
      if (initial) {
        initial = false;
        if (index.direct) open(index.direct);
      }
      return index;
    },
  );
  const catalogue = $derived(listing.data?.catalogue);
  const entries = $derived(listing.data?.entries);
  const writable = $derived(listing.data?.writable ?? []);
  const root = $derived(selected && listing.data?.roots.get(selected.rootId));
  const destination = $derived(writable.find((r) => r.id === createRoot));
  const current = $derived(selected && drafts.get(selected.key));
  const entry = $derived(selected?.entry && entries?.get(selected.entry.id));
  const missing = $derived(!!selected?.entry && !entry?.actions.includes('read'));
  const savedFiles = $derived(listing.data?.files ?? []);
  const files = $derived.by(() => {
    const local: FileRef[] = [];
    for (const { file } of drafts.values()) {
      if (!file.entry || !entries?.has(file.entry.id)) local.push(file);
    }
    return local.length ? savedFiles.concat(local) : savedFiles;
  });
  const dirty = $derived.by(() => {
    const keys = new Set<string>();
    for (const [key, draft] of drafts) if (draft.pending) keys.add(key);
    return keys;
  });
  const resume = $derived.by(() => {
    if (current?.pending) return current;
    for (const key of dirty) return drafts.get(key);
    return current;
  });
  const many = $derived(step === 'files' || !listing.data?.direct || files.length !== 1);
  const viewing = $derived(step === 'edit' || step === 'review');
  const settingsWarning = $derived(
    catalogue?.settings_warning ?? (viewing && current?.document?.settings_warning),
  );
  const canWrite = $derived(
    !!current &&
      (current.document
        ? !!entry?.actions.includes('write') && current.document.file.actions.includes('write')
        : !!root?.can_create),
  );
  const canDelete = $derived(
    !!entry?.actions.includes('delete') && current?.document?.file.actions.includes('delete'),
  );
  const ready = $derived(
    active && !unavailable && !!catalogue && !listing.failed && !listing.loading,
  );
  const reader = resource(
    'config file',
    () => ready && viewing && !!selected?.entry && !missing,
    async (signal) => {
      const file = selected!;
      const doc = result(
        await api.GET(`${configsPath}/file`, {
          params: { path, query: { file_id: file.entry!.id } },
          signal,
        }),
      );
      signal.throwIfAborted();
      const draft = drafts.get(file.key);
      if (draft) draft.refresh(doc);
      else drafts.set(file.key, new Draft(file, doc));
      return doc.file.id;
    },
  );
  const binary = resource<ModSettings>(
    'Factorio mod settings',
    () => ready && !!catalogue?.can_manage_mod_settings,
    async (signal) =>
      result(await api.GET(`${configsPath}/mod-settings`, { params: { path }, signal })),
  );
  const blocked = $derived(!ready || writing || reader.loading || reader.failed);
  const canReload = $derived(ready && !writing && !missing && !reader.loading);
  const cannotChange = $derived(blocked || !!writeBlock || missing || !!current?.conflict);

  function filesView() {
    focused = false;
    step = 'files';
    dialog = undefined;
    error = '';
  }
  function open(file: FileRef, next: 'edit' | 'review' = 'edit') {
    if (current && !current.pending && current.file.key !== file.key)
      drafts.delete(current.file.key);
    selected = file;
    step = next;
    error = '';
    dialog = undefined;
  }
  function create(root?: Root) {
    if (!root) return;
    createRoot = root.id;
    filename = '';
    dialog = 'create';
    error = '';
  }
  const pathError = $derived(
    destination && filename ? checkPath(destination, filename, files) : undefined,
  );
  function add(event: SubmitEvent) {
    event.preventDefault();
    if (!filename || !destination || pathError || blocked) return;
    const file = newFile(destination, filename);
    drafts.set(file.key, new Draft(file));
    open(file);
  }

  function discard() {
    if (!current) return;
    dialog = undefined;
    error = '';
    if (!current.document || missing) {
      drafts.delete(current.file.key);
      selected = undefined;
      filesView();
      return;
    }
    drafts.set(current.file.key, new Draft(current.file, current.document));
    step = 'edit';
  }

  async function reloadFile() {
    const draft = current;
    if (!draft || !canReload) return;
    dialog = undefined;
    error = '';
    const { document, text } = draft;
    await reader.reload();
    // Failed and cancelled reads leave the original document in place. Keep any
    // edits made while the request was in flight, even after a successful read.
    if (draft === current && draft.document !== document && draft.text === text) discard();
  }

  async function mutate(action: 'save' | 'delete') {
    const draft = current;
    if (!draft || !catalogue || cannotChange) return;
    const doc = draft.document;
    if (action === 'delete' ? !canDelete || !doc : !canWrite || !draft.changed) return;
    writing = true;
    error = '';
    try {
      if (action === 'delete' && doc) {
        const deleted = result(
          await api.POST(`${configsPath}/delete`, {
            params: { path },
            body: { id: doc.file.id, revision: doc.revision },
          }),
        );
        drafts.delete(draft.file.key);
        selected = undefined;
        filesView();
        center.notify({ message: truncateMessage(deleted.message), tone: 'positive' });
      } else {
        const content = draft.content();
        if (
          content.length > catalogue.max_bytes ||
          new TextEncoder().encode(content).length > catalogue.max_bytes
        ) {
          error = 'File exceeds the limit of ' + bytes(catalogue.max_bytes) + '.';
          return;
        }
        const saved = doc
          ? result(
              await api.POST(`${configsPath}/write`, {
                params: { path },
                body: { id: doc.file.id, revision: doc.revision, content },
              }),
            )
          : result(
              await api.POST(`${configsPath}/create`, {
                params: { path },
                body: { root_id: draft.file.rootId, relative_path: draft.file.path, content },
              }),
            );
        const file = existing(saved.file);
        drafts.delete(draft.file.key);
        drafts.set(file.key, new Draft(file, saved));
        open(file);
        center.notify({
          message: truncateMessage(saved.warning || 'Config saved.'),
          tone: saved.warning ? 'warning' : 'positive',
        });
      }
      refreshVersion++;
    } catch (cause) {
      dialog = undefined;
      error = errorMessage(cause);
      if (cause instanceof ApiError && cause.status === 412) {
        draft.conflict = true;
        step = 'review';
        refreshVersion++;
      } else if (!(cause instanceof ApiError) || ![400, 422].includes(cause.status))
        refreshVersion++;
    } finally {
      writing = false;
    }
  }

  $effect(() => {
    if (!active) {
      focused = false;
      dialog = undefined;
    }
  });
</script>

<svelte:window
  onbeforeunload={(event) => {
    if (writing || dirty.size) event.preventDefault();
  }}
  onkeydown={(event) => {
    if (active && focused && event.key === 'Escape' && !dialog && !event.defaultPrevented)
      focused = false;
  }}
/>

{#snippet feedback()}
  {#if listing.retry}
    <button onclick={listing.retry}>Retry catalogue</button>
  {:else if reader.retry}
    <button onclick={reader.retry}>Retry file</button>
  {/if}
  {#if binary.retry}<button onclick={binary.retry}>Retry mod settings</button>{/if}
  {#if error}<ErrorToast title="Configs" message={error} />{/if}
  {#if settingsWarning}<div class="notice warning" role="alert">
      {settingsWarning}
    </div>{/if}
  {#if writeBlock}<div class="notice warning" role="status">{writeBlock}</div>{/if}
{/snippet}

<div class="configs" class:focused aria-busy={writing || listing.loading || reader.loading}>
  {@render feedback()}
  {#if catalogue}
    <div class="panel-body">
      {#if many}
        <div class="steps action-group" role="group" aria-label="Config workflow">
          <button
            class:chosen={step === 'files'}
            aria-current={step === 'files' ? 'step' : undefined}
            disabled={writing}
            onclick={filesView}><span>1</span>Files</button
          >
          <button
            class:chosen={step === 'edit' || step === 'binary'}
            aria-current={step === 'edit' || step === 'binary' ? 'step' : undefined}
            disabled={writing || !current || step === 'binary'}
            onclick={() => (step = 'edit')}><span>2</span>Edit</button
          >
          <button
            class:chosen={step === 'review'}
            aria-current={step === 'review' ? 'step' : undefined}
            disabled={writing ||
              !(step === 'files' ? resume : current)?.pending ||
              step === 'binary'}
            onclick={() => {
              if (step === 'files' && resume) open(resume.file, 'review');
              else step = 'review';
            }}><span>3</span>Review</button
          >
        </div>
        <div class="catalogue" hidden={step !== 'files'}>
          <Catalogue
            {path}
            roots={catalogue.roots}
            defaultTarget={writable[0]}
            {files}
            {dirty}
            selected={selected?.key}
            blocked={!ready || writing}
            refreshing={listing.loading}
            refresh={() => {
              error = '';
              void listing.reload();
            }}
            {open}
            {create}
            modSettings={catalogue.can_manage_mod_settings ? binary.data : null}
            manageBinary={() => {
              step = 'binary';
              error = '';
            }}
          />
          {#if resume}
            <button class="resume" disabled={writing} onclick={() => open(resume.file)}
              ><Icon name="arrow-right" />{resume.pending ? 'Resume draft' : 'Reopen file'}</button
            >
          {/if}
        </div>
      {/if}
      {#if step === 'binary' && binary.data && catalogue.can_manage_mod_settings}
        <Binary
          {path}
          data={binary.data}
          blocked={blocked || !!writeBlock || binary.loading || binary.failed}
          bind:writing
          {active}
          refresh={() => refreshVersion++}
          close={filesView}
        />
      {:else if viewing}
        {#if current && root}
          {#if missing}
            <div class="notice error" role="alert">
              File unavailable. Copy your draft before discarding it.
            </div>
          {:else if current.conflict}
            <div class="notice warning" role="alert">
              The file or its location changed. Compare your draft with the latest version before
              saving.
              {#if step === 'review'}<button
                  disabled={blocked}
                  onclick={() => {
                    if (current) current.conflict = false;
                    error = '';
                    if (!current?.changed) step = 'edit';
                  }}>Use latest as base</button
                >
              {:else}<button onclick={() => (step = 'review')}>Review latest</button>{/if}
            </div>
          {/if}
          {#key current}
            <DeferredPanel
              active={viewing}
              label="editor"
              load={() => import('./FileEditor.svelte')}
            >
              {#snippet children(Editor)}
                <Editor
                  {active}
                  draft={current}
                  {root}
                  {path}
                  {preferences}
                  {many}
                  {writing}
                  bind:focused
                  readOnly={!canWrite}
                  {canReload}
                  canDelete={!!canDelete}
                  blocked={cannotChange}
                  reviewing={step === 'review'}
                  review={() => (step = 'review')}
                  edit={() => (step = 'edit')}
                  close={filesView}
                  confirm={(kind) => (dialog = kind)}
                  save={() => mutate('save')}
                />
              {/snippet}
            </DeferredPanel>
          {/key}
        {:else if reader.loading || listing.loading}<p class="muted" role="status">Opening file…</p>
        {:else if !reader.failed}<p class="muted">This file is no longer available.</p>{/if}
      {/if}
    </div>
  {:else if listing.loading}<p class="panel muted" role="status">Loading configs…</p>{/if}
</div>

{#if dialog === 'create'}
  <Dialog title="New file" flush onclose={() => (dialog = undefined)}>
    <form
      class="field-grid validated-fields"
      id={createForm}
      onsubmit={add}
      data-dialog-draft={!!filename}
    >
      <label class="field-cell"
        ><span class="field-label">Folder</span><select bind:value={createRoot}
          >{#each writable as item (item.id)}<option value={item.id}>{item.label}</option
            >{/each}</select
        ></label
      >
      <label class="field-cell"
        ><span class="field-label"
          >{destination?.mode === 'tree' ? 'Relative path' : 'Filename'}</span
        ><input
          bind:value={filename}
          aria-invalid={!!pathError}
          aria-describedby={pathError ? createForm + '-error' : undefined}
          required
          spellcheck="false"
          autocomplete="off"
          placeholder={destination?.mode === 'tree'
            ? 'folder/file' + (destination?.suffixes[0] ?? '')
            : undefined}
        /></label
      >
      {#if pathError}<FieldError id={createForm + '-error'} message={pathError} />{/if}
      <div class="field-cell">
        <p class="notice">The file will be created when you save the draft.</p>
      </div>
    </form>
    {#snippet footerActions()}
      <button
        type="submit"
        class="primary"
        form={createForm}
        disabled={!filename || !!pathError || blocked}>Start draft</button
      >
    {/snippet}
  </Dialog>
{:else if dialog && current}
  {@const deleting = dialog === 'delete'}
  {@const reload = dialog === 'reload'}
  <Dialog
    title={deleting ? 'Delete file?' : reload ? 'Reload from disk?' : 'Discard draft?'}
    busy={writing}
    onclose={() => (dialog = undefined)}
  >
    <p>
      {deleting ? 'Permanently delete' : 'Discard unsaved changes to'}
      <strong>{current.file.path}</strong>?
    </p>
    {#if deleting && current.pending}<p>The unsaved draft will also be removed.</p>{/if}
    {#snippet footerActions()}
      <button disabled={writing} onclick={() => (dialog = undefined)}>Cancel</button>
      <button
        class="danger"
        disabled={deleting ? cannotChange : reload ? !canReload : writing}
        onclick={() => {
          if (deleting) void mutate('delete');
          else if (reload) void reloadFile();
          else discard();
        }}>{deleting ? 'Delete' : reload ? 'Discard & reload' : 'Discard'}</button
      >
    {/snippet}
  </Dialog>
{/if}

<style>
  .configs {
    display: grid;
    gap: 10px;
    grid-template-columns: minmax(0, 1fr);
    container-type: inline-size;
  }
  .panel-body {
    display: flex;
    flex-direction: column;
    min-height: 0;
    background: var(--mod-card);
    border: 1px solid var(--mod-border);
    height: clamp(480px, 70dvh, 1000px);
  }
  .focused {
    position: fixed;
    inset: 0;
    background: var(--mod-bg);
    padding: 10px;
    z-index: 10;
    grid-template-rows: auto;
    align-content: start;
    overflow: auto;
  }
  .focused .panel-body {
    height: calc(100dvh - 20px);
  }
  .steps {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    border: none;
    border-bottom: 1px solid var(--mod-border);
  }
  .steps button {
    color: var(--mod-muted);
    justify-content: start;
    gap: 12px;
  }
  .steps .chosen {
    background: var(--mod-accent-surface);
    box-shadow: inset 0 2px var(--mod-accent);
    color: var(--mod-accent-text);
  }
  .catalogue:not([hidden]) {
    position: relative;
    display: flex;
    flex-direction: column;
    min-height: 0;
    flex: 1;
  }
  .resume {
    position: absolute;
    bottom: 0;
    right: 0;
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
    border: 0;
    border-left: 1px solid var(--mod-border);
  }
  .warning {
    color: var(--mod-warning-text);
    background: var(--mod-warning-surface);
  }
  .notice {
    padding: 8px 12px;
    font-size: 0.8rem;
  }
  .notice button {
    min-height: 30px;
    margin-left: 8px;
  }
  .panel-body > p {
    padding: 12px;
  }
  form {
    grid-template-columns: minmax(0, 1fr);
  }
  @container (max-width:440px) {
    .steps button {
      padding-inline: 8px;
      gap: 6px;
    }
    .resume {
      position: static;
      border-top: 1px solid var(--mod-border);
    }
  }
</style>
