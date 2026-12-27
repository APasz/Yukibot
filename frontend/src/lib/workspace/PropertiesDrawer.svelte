<script lang="ts">
  import ErrorToast from '../notifications/ErrorToast.svelte';
  import { getAbortSignal, untrack } from 'svelte';
  import { api, ApiError, readSignal, validatedData, errorMessage } from '../api';
  import { useNotificationBar, useRecovery } from '../notifications';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import PropertyFields from './PropertyFields.svelte';
  import InstanceActions from './InstanceActions.svelte';
  import type { Runtime } from './model';
  import { appPage, propertiesPath, validationMessages, type InstancePath } from './api';
  import {
    changes,
    controls,
    mergeSaved,
    type Properties,
    type Snapshot,
    type Values,
  } from './properties';

  const notificationBar = useNotificationBar();
  let {
    open,
    canEdit,
    artwork,
    onclose,
    onupdate,
    updateHint,
    path,
    runtime,
    onsync,
  }: {
    open: boolean;
    canEdit: boolean;
    artwork: boolean;
    onclose: () => void;
    onupdate?: () => void;
    updateHint: string | null;
    path: InstancePath;
    runtime: Runtime;
    onsync: (snapshot: Snapshot) => void;
  } = $props();
  const formId = $props.id();
  let config = $state.raw<Properties>();
  let draft = $state<Values>();
  let pending = $state<'load' | 'save' | 'action' | null>(null);
  let error = $state('');
  let stale = $state(false);
  let review = $state(false);
  let lifetime: AbortSignal;
  const loadNotice = useRecovery().load('Properties', load);
  const groups = $derived(config && draft && controls(config, draft));
  const edits = $derived(config && draft ? changes(config, draft, groups) : []);

  $effect(() => {
    if (!open || !canEdit) return;
    lifetime = getAbortSignal();
    untrack(() => {
      if (!edits.length && !pending) void load();
    });
    return () => {
      if (pending === 'load') pending = null;
      loadNotice.clear();
    };
  });

  function syncStatus(key: 'enabled' | 'running') {
    const live = $derived(runtime[key]);
    $effect(() => {
      const value = live;
      untrack(() => {
        if (config && value != null && config[key] !== value) config = { ...config, [key]: value };
      });
    });
  }
  syncStatus('enabled');
  syncStatus('running');

  async function load() {
    if (!open || !canEdit || pending) return;
    const signal = lifetime;
    const atRequest = runtime;
    pending = 'load';
    error = '';
    if (!stale) config = undefined;
    try {
      const data = validatedData(
        await api.GET(propertiesPath, { params: { path }, signal: readSignal(signal) }),
        validationMessages,
      );
      if (signal.aborted) return;
      loadNotice.clear();
      // A live event can arrive after the node reads the configuration but before GET returns.
      if (runtime !== atRequest) {
        data.enabled = runtime.enabled ?? data.enabled;
        data.running = runtime.running ?? data.running;
      }
      config = data;
      draft = { ...data.values };
      onsync(data);
      stale = false;
      review = false;
    } catch (reason) {
      if (signal.aborted) return;
      // Only an explicit Discard & reload may replace an existing draft.
      if (stale) error = errorMessage(reason);
      else loadNotice.failed(reason);
    } finally {
      if (!signal.aborted) pending = null;
    }
  }

  async function save(event: SubmitEvent) {
    event.preventDefault();
    if (!config || !draft || !edits.length || pending || stale) return;
    pending = 'save';
    error = '';
    const sent = $state.snapshot(draft);
    try {
      const snapshot = validatedData(
        await api.PUT(propertiesPath, {
          params: { path },
          body: { revision: config.revision, values: sent },
        }),
        validationMessages,
      );
      draft = mergeSaved(draft, sent, snapshot.values);
      config = { ...config, ...snapshot };
      review = false;
      onsync(snapshot);
    } catch (reason) {
      stale = reason instanceof ApiError && reason.status === 412;
      error = errorMessage(reason);
    } finally {
      pending = null;
    }
  }

  function discard() {
    if (!config) return;
    if (stale) {
      void load();
      return;
    }
    draft = { ...config.values };
    review = false;
    error = '';
  }
</script>

{#if open}
  <Dialog
    title="Properties"
    layout="drawer"
    flush
    closeLabel="Close properties"
    busy={pending === 'action' || pending === 'save'}
    {onclose}
  >
    <div class="body">
      {#if artwork}
        <a class="shortcut" href={appPage(path, 'artwork')} target="_blank" rel="noopener">
          <Icon name="artwork" />
          <span>Artwork<small>Banner, icon and live channels</small></span>
          <Icon name="external" />
        </a>
      {/if}
      {#if canEdit}
        {#if pending === 'load'}
          <p class="feedback" role="status">Loading properties…</p>
        {:else if config && draft && groups}
          {#if onupdate}
            <button class="shortcut" disabled={!!pending} onclick={onupdate}>
              <Icon name="download" />
              <span
                >Game update{#if updateHint}<small>{updateHint}</small>{/if}</span
              >
              <Icon name="right" />
            </button>
          {/if}
          <form id={formId} onsubmit={save} data-dialog-draft={edits.length > 0}>
            <PropertyFields {config} {groups} bind:draft />
          </form>
          <InstanceActions
            bind:config
            {path}
            disabled={!!pending}
            onbusy={(busy) => (pending = busy ? 'action' : null)}
          />
        {:else}
          <p class="feedback muted" role="status">Properties unavailable.</p>
        {/if}
      {/if}
    </div>
    {#snippet footer()}
      {#if canEdit && config && draft && pending !== 'load'}
        {#if error}<ErrorToast title="Properties" message={error} />{/if}
        {#if review && edits.length}
          <div class="review">
            {#each edits as edit}
              <div class="change">
                <div><strong>{edit.label}</strong><br />{edit.before} → {edit.after}</div>
                <button type="button" aria-label="Undo {edit.label}" onclick={edit.undo}
                  ><Icon name="undo" />Undo</button
                >
              </div>
            {/each}
          </div>
        {/if}
        <div class="save-bar" {@attach notificationBar}>
          <button
            type="button"
            class="save-bar-status"
            class:dirty={edits.length > 0}
            aria-expanded={review && edits.length > 0}
            disabled={!edits.length}
            onclick={() => (review = !review)}
          >
            {#if pending === 'save'}Saving…
            {:else if edits.length}{edits.length} unsaved <Icon name="chevron-down" />
            {:else}Saved{/if}
          </button>
          <div class="save-bar-actions action-group">
            <button
              type="button"
              disabled={!!pending || (!edits.length && !stale)}
              onclick={discard}
            >
              <Icon name="undo" />{stale ? 'Discard & reload' : 'Discard'}
            </button>
            <button
              type="submit"
              form={formId}
              class="primary"
              disabled={!!pending || !edits.length || stale}
            >
              <Icon name="save" />Save
            </button>
          </div>
        </div>
      {/if}
    {/snippet}
  </Dialog>
{/if}

<style>
  .shortcut {
    width: 100%;
    text-align: left;
    border-width: 0 0 1px;
    padding: 12px var(--panel-padding);
    gap: 12px;
    color: var(--mod-accent-text);
  }
  a.shortcut {
    display: flex;
    align-items: center;
    border-bottom: 1px solid var(--mod-border);
    background: var(--mod-card);
    font-weight: 600;
  }
  a.shortcut:hover {
    background: var(--mod-accent-wash);
  }
  .shortcut span {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
    white-space: normal;
    color: var(--mod-text);
  }
  .shortcut small {
    display: block;
    color: var(--mod-muted);
    font-weight: 500;
    margin-top: 3px;
  }
  .body,
  form {
    display: flex;
    flex-direction: column;
  }
  .body {
    container-type: inline-size;
    min-height: 100%;
  }
  form {
    flex: 1;
  }
  .review {
    overflow: auto;
    max-height: 32dvh;
  }
  .change,
  .feedback {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    font-size: 0.8125rem;
    padding: 8px 12px;
    overflow-wrap: anywhere;
    border-top: 1px solid var(--mod-border);
  }
  .change button {
    flex-shrink: 0;
  }
  .save-bar {
    flex: none;
    position: static;
    padding-bottom: env(safe-area-inset-bottom);
    box-shadow: none;
    border-width: 1px 0 0;
  }
  .save-bar .save-bar-status {
    flex: 0 1 auto;
    width: auto;
    color: var(--mod-muted);
    opacity: 1;
    background: transparent;
    border: 0;
    font-weight: 400;
  }
  .save-bar-status::before {
    content: '';
    height: 6px;
    width: 6px;
    background: currentColor;
  }
  .save-bar .dirty {
    color: var(--mod-accent-text);
  }
  .save-bar button {
    font-size: 0.75rem;
  }
  .save-bar .save-bar-actions {
    border-width: 0 0 0 1px;
    width: auto;
    flex: 0 0 auto;
  }
  @media (max-width: 380px) {
    .save-bar button {
      padding: 8px;
    }
    .save-bar-status :global(svg) {
      display: none;
    }
  }
</style>
