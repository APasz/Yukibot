<script lang="ts">
  import { usePortalClock } from '../../portal-clock';
  import ChoiceLatch from '../../ChoiceLatch.svelte';
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { onDestroy, untrack } from 'svelte';
  import { api, ApiError, errorMessage, readSignal } from '../../api';
  import { useRecovery, type NotificationHandle } from '../../notifications';
  import type { LauncherDraft } from './launcherDraft.svelte';
  import type { MetadataNotices } from './metadataNotices';
  import Icon from '../../Icon.svelte';
  import { metadataPath, type InstancePath } from '../api';
  import { result } from '../requests';
  import { types, type Row, type Schema } from './catalogue';
  import {
    fileChanges,
    fileReference,
    launcher,
    missingFiles,
    onExpiry,
    retainChoices,
    type FileChoice,
    type FileLinks,
    type Provider,
  } from './metadata';
  import LauncherCandidates from './LauncherCandidates.svelte';

  const clock = usePortalClock();
  type Mode = Schema['LauncherLookupMode'];
  let {
    path,
    active,
    notices,
    revision,
    id,
    providers,
    reload,
    pages = $bindable(),
    type = $bindable(),
    draft,
  }: {
    path: InstancePath;
    active: boolean;
    notices: MetadataNotices;
    revision: string;
    id: string;
    providers: Provider[];
    reload: () => void;
    pages: Row['mod_pages'];
    type: Row['mod_type'];
    draft: LauncherDraft;
  } = $props();

  const lifetime = new AbortController();
  const preview = $derived(draft.preview);
  let validation = $state('');
  let feedback: NotificationHandle | undefined;
  const inspection = useRecovery().load('launcher metadata', () => lookup('inspect'));
  let inspectionStarted = false;
  let refreshSaved = $state(false);
  let url = $state('');
  let useIds = $state(false);
  let projectId = $state<number>();
  let fileId = $state<number>();
  let fieldset: HTMLFieldSetElement;
  const editing = $derived(!!draft.manual);
  const savedUrl = $derived(
    (draft.manual && preview?.proposed[launcher(draft.manual).field]) || '',
  );
  const savedIds = $derived(
    draft.manual === 'CURSEFORGE' ? preview?.proposed.curseforge_reference : undefined,
  );
  const edited = $derived(
    editing &&
      (url !== savedUrl || projectId !== savedIds?.project_id || fileId !== savedIds?.file_id),
  );
  const pageUrls = $derived(pages.map((page) => page.url));
  const gaps = $derived(
    draft.previewId && preview && !draft.expired ? missingFiles(preview, providers) : undefined,
  );

  onDestroy(() => {
    lifetime.abort();
    feedback?.dismiss();
  });

  $effect(() => {
    if (!active) {
      inspection.clear();
      feedback?.dismiss();
    } else if (!inspectionStarted) {
      // The import can finish after the user has returned to Details.
      inspectionStarted = true;
      void untrack(() => lookup('inspect'));
    }
  });

  $effect(() => {
    if (!draft.previewId || !preview?.expires_at) return;
    return onExpiry(preview.expires_at, () => (draft.expired = true));
  });

  function edit(provider?: Provider) {
    validation = '';
    draft.manual = provider;
    url = savedUrl;
    useIds =
      !!savedIds || (provider === 'CURSEFORGE' && !url && !preview?.curseforge_api_available);
    projectId = savedIds?.project_id;
    fileId = savedIds?.file_id;
  }

  function submitFile(provider: Provider) {
    if (useIds) {
      if (!projectId || !fileId) {
        fieldset.form?.reportValidity();
        return;
      }
      chooseFile({ provider: 'CURSEFORGE', reference: { project_id: projectId, file_id: fileId } });
    } else chooseFile({ provider, url: url.trim() });
  }

  function choosePage(candidate: Schema['ModPageCandidate']) {
    const options = preview?.pages?.providers.find(
      (group) => group.provider === candidate.provider,
    )?.candidates;
    const index = pages.findIndex((page) =>
      options?.some((option) => option.page.url === page.url),
    );
    const next = pages.slice();
    next.splice(index < 0 ? pages.length : index, 1, { ...candidate.page });
    if (preview?.files?.providers.some((group) => group.provider === candidate.provider)) {
      // A release from the replaced project cannot be carried over to the new one.
      void lookup('detect', candidate, next);
    } else pages = next;
  }

  function chooseFile(choice: FileChoice) {
    void lookup('fetch', choice);
  }

  async function lookup(
    mode: Mode,
    choice?: FileChoice | Schema['ModPageCandidate'],
    links = pages,
  ) {
    if (draft.pending || (mode !== 'inspect' && !fieldset.form?.reportValidity())) return;
    const selected =
      choice && !draft.expired ? [choice.provider] : mode === 'detect' ? gaps : undefined;
    const base = selected ? draft.previewId : undefined;
    const body: Schema['LauncherLookup'] = {
      revision,
      id,
      mode,
      base_preview_id: base,
      providers: selected,
      mod_pages: mode === 'inspect' ? undefined : links,
      ...(preview && (choice || mode === 'detect')
        ? fileChanges(preview, selected ?? providers, choice, refreshSaved)
        : { clear: [] }),
    };
    draft.pending = true;
    validation = '';
    feedback?.dismiss();
    const inspecting = mode === 'inspect' && !preview;
    try {
      const next = result(
        await api.POST(`${metadataPath}/preview`, {
          params: { path },
          body,
          signal: inspecting ? readSignal(lifetime.signal) : lifetime.signal,
        }),
      );
      if (lifetime.signal.aborted) return;
      inspection.clear();
      if (!choice && mode !== 'detect') refreshSaved = mode === 'fetch';
      draft.preview = selected && preview ? retainChoices(next, preview, selected) : next;
      draft.mode = mode;
      draft.expired = false;
      if (mode !== 'inspect') {
        pages = next.mod_pages.map((page) => ({ ...page }));
        feedback = notices.lookup(next);
      }
      if (!draft.manual || !next.provider_errors.some((issue) => issue.provider === draft.manual))
        edit();
    } catch (cause) {
      if (lifetime.signal.aborted) return;
      if (cause instanceof ApiError && cause.status === 412) {
        if (base) draft.expired = true;
        reload();
        validation = errorMessage(cause);
      } else if (inspecting) {
        inspection.failed(cause);
      } else if (cause instanceof ApiError && [400, 409, 422].includes(cause.status)) {
        validation = errorMessage(cause);
      } else {
        feedback = notices.notify({ tone: 'negative', message: errorMessage(cause) });
      }
    } finally {
      if (!lifetime.signal.aborted) draft.pending = false;
    }
  }
</script>

{#snippet source(links: FileLinks, provider: Provider)}
  {@const href = links[launcher(provider).field]}
  {#if href}
    <a {href} target="_blank" rel="noreferrer"
      >{href.replace(/^https:\/\/(www\.)?/, '')} <Icon name="external" /></a
    >
  {:else}
    {fileReference(links, provider) ?? 'No file linked'}
  {/if}
{/snippet}

<fieldset
  bind:this={fieldset}
  disabled={draft.pending}
  aria-busy={draft.pending}
  data-dialog-draft={draft.pending || edited}
>
  {#if validation}
    <ErrorToast title="Launcher metadata" message={validation} />
  {/if}
  {#if !preview && !draft.pending && inspection.fallback}
    <button type="button" onclick={inspection.fallback}>Retry launcher metadata</button>
  {/if}
  {#if preview}
    {@const review = preview}
    <div class="action-group tools">
      <button
        type="button"
        class="primary"
        disabled={editing || gaps?.length === 0}
        onclick={() => lookup('detect')}><Icon name="search" />Detect</button
      >
      <button type="button" disabled={editing || !!draft.previewId} onclick={() => lookup('pages')}
        >Find pages</button
      >
      <button
        type="button"
        disabled={editing || !!draft.previewId || !pages.length}
        onclick={() => lookup('files')}>Match files</button
      >
      {#if providers.some((provider) => fileReference(review.current, provider))}
        <button
          type="button"
          disabled={editing || !!draft.previewId}
          onclick={() => lookup('fetch')}><Icon name="refresh" />Refresh saved</button
        >
      {/if}
    </div>
    {#if draft.previewId}
      <div class="summary">
        <span role="status"
          >{draft.expired ? 'Preview expired' : 'Ready to save'}{review.expires_at && !draft.expired
            ? ' by ' + clock().timeWithSeconds(review.expires_at)
            : ''}</span
        >
        <button type="button" disabled={editing} onclick={() => lookup('inspect')}
          ><Icon name="undo" />Reset files</button
        >
      </div>
    {:else if draft.mode === 'inspect'}
      <p>Detect missing pages and releases, or set a file for each provider.</p>
    {/if}
    {#each providers as provider}
      {@const { label, field } = launcher(provider)}
      {@const current = fileReference(review.current, provider)}
      {@const proposed = fileReference(review.proposed, provider)}
      {@const projects = review.pages?.providers.find((group) => group.provider === provider)}
      {@const files = review.files?.providers.find((group) => group.provider === provider)}
      {@const selected = review.proposed[field]}
      {@const cleared = review.clear.includes(provider)}
      {@const issues = review.provider_errors.filter((issue) => issue.provider === provider)}
      <section aria-label={label}>
        <div class="heading">
          <strong>{label}</strong>
          {#if draft.manual !== provider}
            <button type="button" disabled={editing} onclick={() => edit(provider)}
              ><Icon name="link" />Set file</button
            >
            {#if current && !cleared}
              <button
                class="danger"
                type="button"
                disabled={editing}
                onclick={() => chooseFile({ provider, url: null })}>Clear</button
              >
            {/if}
          {/if}
        </div>
        <div class="sources">
          <span>Saved</span>
          <div>{@render source(review.current, provider)}</div>
          {#if cleared}
            <span class="notice warning">On save</span><span class="notice warning"
              >Remove launcher metadata</span
            >
          {:else if current !== proposed}
            <strong>On save</strong>
            <div>{@render source(review.proposed, provider)}</div>
          {/if}
        </div>
        {#if issues.length}
          <details>
            <summary>Lookup unavailable · {current ? 'Keep saved file' : 'No file added'}</summary>
            {#each issues as issue}<p>{issue.message}</p>{/each}
          </details>
        {/if}
        {#if provider === 'CURSEFORGE' && !review.curseforge_api_available && !issues.length}
          <p>No API key. Project and file IDs can be saved unverified.</p>
        {/if}
        {#if draft.manual === provider}
          <div class="manual">
            {#if provider === 'CURSEFORGE'}
              <ChoiceLatch
                label="File reference"
                options={['URL', 'Project and file IDs']}
                bind:checked={useIds}
              />
            {/if}
            {#if useIds}
              <div class="ids">
                <label
                  >Project ID<input
                    type="number"
                    min="1"
                    max={Number.MAX_SAFE_INTEGER}
                    required
                    bind:value={projectId}
                  /></label
                >
                <label
                  >File ID<input
                    type="number"
                    min="1"
                    max={Number.MAX_SAFE_INTEGER}
                    required
                    bind:value={fileId}
                  /></label
                >
              </div>
            {:else}
              <label
                >{label} file URL<input
                  type="url"
                  pattern="https://.+"
                  required
                  placeholder="https://…"
                  bind:value={url}
                /></label
              >
            {/if}
            <div class="action-group">
              <button type="button" onclick={() => edit()}>Discard</button>
              <button type="button" class="primary" onclick={() => submitFile(provider)}
                >Preview file</button
              >
            </div>
          </div>
        {:else if !editing}
          {#if projects && !projects.error}
            {#if !projects.candidates.length}<p>No matching projects.</p>{/if}
            <LauncherCandidates
              candidates={projects.candidates}
              selected={pageUrls}
              {choosePage}
              {chooseFile}
            />
          {/if}
          {#if files && !files.error}
            {#if !files.candidates.length}<p>No matching releases.</p>{/if}
            <LauncherCandidates
              candidates={files.candidates}
              selected={selected ? [selected] : []}
              {choosePage}
              {chooseFile}
            />
          {/if}
        {/if}
      </section>
    {/each}
    {#if review.suggested_mod_type}
      {@const suggested = review.suggested_mod_type}
      <div class="summary">
        <span
          >{review.suggestion_provider ? launcher(review.suggestion_provider).label : 'Provider'} suggests
          <strong>{types[suggested]}</strong></span
        >
        <button
          type="button"
          disabled={type === suggested || editing}
          onclick={() => (type = suggested)}>{type === suggested ? 'Selected' : 'Use type'}</button
        >
      </div>
    {/if}
  {/if}
  {#if draft.pending}<p role="status">
      <Icon name="spinner" spin /> Checking launcher metadata…
    </p>{/if}
</fieldset>

<style>
  fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    min-width: 0;
    font-size: 0.78rem;
    line-height: 1.55;
    color: var(--mod-muted);
    overflow-wrap: anywhere;
  }
  .action-group {
    border-width: 0 0 1px;
  }
  summary {
    cursor: pointer;
    color: var(--mod-warning-text);
  }
  p,
  summary,
  .notice:not(span) {
    padding: 8px 12px;
  }
  .summary,
  .heading {
    display: flex;
    align-items: center;
    gap: 8px;
    padding-left: 12px;
    border-block: 1px solid var(--mod-border);
  }
  .summary {
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
  }
  .summary span,
  .heading strong {
    flex: 1;
  }
  .summary button,
  .heading button {
    background: transparent;
    border-width: 0 0 0 1px;
    font-size: 0.76rem;
  }
  strong {
    color: var(--mod-text);
  }
  .heading strong {
    font-size: 0.85rem;
  }
  .sources {
    display: grid;
    grid-template-columns: 4rem minmax(0, 1fr);
    gap: 4px 8px;
    padding: 10px 12px;
  }
  a,
  .sources strong {
    color: var(--mod-accent-text);
  }
  a:hover {
    text-decoration: underline;
  }
  .manual {
    display: grid;
    gap: 10px;
    padding: 10px 12px;
    background: var(--mod-card-2);
  }
  .manual .action-group {
    border-width: 1px;
  }
  .ids {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }
  @media (max-width: 600px) {
    input {
      font-size: 1rem;
    }
    .tools > button {
      flex: 1 1 0;
      padding-inline: 5px;
    }
    .tools:has(:nth-child(4)) > button {
      flex-basis: 50%;
    }
    .sources {
      grid-template-columns: 3.25rem minmax(0, 1fr);
      column-gap: 5px;
    }
  }
</style>
