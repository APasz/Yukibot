<script lang="ts">
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { untrack } from 'svelte';
  import { api, ApiError, errorMessage } from '../../api';
  import { notificationsFor, truncateMessage, useNotificationBar } from '../../notifications';
  import { resource } from '../../resource.svelte';
  import { savesPath, type InstancePath } from '../api';
  import DeferredPanel from '../DeferredPanel.svelte';
  import { result } from '../requests';
  import {
    reconcileListing,
    selectable,
    type Change,
    type Operation,
    type Row,
    type Run,
    type Panel,
    type Listing,
  } from './catalogue';
  import SaveList from './SaveList.svelte';
  import Details from './Details.svelte';
  import Targets from './Targets.svelte';
  import Icon from '../../Icon.svelte';

  let {
    path,
    active,
    unavailable,
    userId,
    running,
    selectionBlock,
    selecting = $bindable(false),
  }: {
    path: InstancePath;
    active: boolean;
    unavailable: boolean;
    userId: string;
    running: boolean | null;
    selectionBlock?: string;
    selecting?: boolean;
  } = $props();

  const center = untrack(() => notificationsFor(userId));
  const notificationBar = useNotificationBar();
  let panel = $state.raw<Panel>();
  let proposed = $state<string>();
  let operation = $state<Operation>();
  const writing = $derived(operation !== undefined);
  // An open upload review can retry a rejected destination without a catalogue scan.
  const waitForWrite = $derived(writing && (operation !== 'apply' || panel?.kind !== 'upload'));
  let error = $state('');
  let refreshVersion = $state(0);

  // A read started before a write or inspection cannot validate its result.
  function invalidate() {
    refreshVersion++;
  }

  function close() {
    panel = undefined;
    error = '';
  }

  const listing = resource<Listing>(
    'saves',
    () => active && !unavailable && !waitForWrite,
    async (signal) => {
      // A power transition or a completed Settings write can change the available actions.
      void refreshVersion;
      void running;
      void selectionBlock;
      const reply = await api.GET(`${savesPath}/catalogue`, { params: { path }, signal });
      signal.throwIfAborted();
      if ([401, 403, 404].includes(reply.response.status)) {
        proposed = undefined;
        close();
      }
      const previous = listing.data;
      const next = reconcileListing(result(reply), previous);
      const changed = previous?.catalogue.revision !== next.catalogue.revision;
      const target = proposed && next.view.byId.get(proposed)?.row;
      const staleSelection = proposed && (changed || !target || !selectable(target));
      const staleDetails =
        panel && panel.kind !== 'upload' && (changed || !next.view.byId.has(panel.id));
      if (staleSelection || staleDetails) {
        proposed = undefined;
        if (panel?.kind !== 'upload') {
          close();
          error = 'Saves changed. Review the updated list before continuing.';
        }
      }
      return next;
    },
  );
  const data = $derived(listing.data);
  const blocked = $derived(!active || unavailable || writing || listing.loading || listing.failed);
  const draft = $derived(proposed ? data?.view.byId.get(proposed)?.row : undefined);
  const detail = $derived(
    panel && panel.kind !== 'upload' ? data?.view.byId.get(panel.id) : undefined,
  );

  $effect(() => {
    if (!active) close();
  });

  const run: Run = async (action, request) => {
    if (blocked || (action === 'select' && selectionBlock)) return;
    operation = action;
    selecting = action === 'select';
    error = '';
    try {
      const response = await request();
      center.notify({ message: truncateMessage(response.message), tone: 'positive' });
      close();
      proposed = undefined;
      invalidate();
    } catch (cause) {
      const status = cause instanceof ApiError ? cause.status : null;
      const correctable = status === 400 || status === 409 || status === 422;
      if (!correctable) {
        close();
        proposed = undefined;
      }
      if (!correctable || action !== 'apply') invalidate();
      error = errorMessage(cause);
      if (
        action === 'apply' &&
        data?.catalogue.policy.format === 'live' &&
        (!status || status >= 500)
      ) {
        error +=
          ' The game may have accepted the upload. Check the refreshed list before uploading again.';
      }
    } finally {
      selecting = false;
      operation = undefined;
    }
  };

  function change(action: Change, row: Row) {
    if (!data || !row.actions.includes(action)) return;
    const body = { id: row.id, revision: data.catalogue.revision };
    void run(action, async () =>
      result(await api.POST(`${savesPath}/${action}`, { params: { path }, body })),
    );
  }

  function preview(row?: Row) {
    error = '';
    proposed = proposed === row?.id ? undefined : row?.id;
  }
</script>

{#snippet feedback()}
  {#if listing.retry}
    <button onclick={listing.retry}>Retry catalogue</button>
  {/if}
{/snippet}

{#if error}<ErrorToast title="Saves" message={error} />{/if}

<div class="saves" aria-busy={writing || listing.loading}>
  {#if !panel && !draft}{@render feedback()}{/if}
  {#if data}
    {@const { catalogue, view } = data}
    <SaveList
      {catalogue}
      {view}
      {path}
      {blocked}
      {writing}
      {selectionBlock}
      {proposed}
      refreshing={listing.loading}
      refresh={() => {
        error = '';
        void listing.reload();
      }}
      open={(next) => {
        error = '';
        panel = next;
      }}
      {preview}
    />
    {#if draft}
      <div class="save-bar" {@attach active ? notificationBar : undefined}>
        <Targets current={view.current} proposed={draft} />
        <div class="save-bar-actions action-group">
          <button disabled={writing} onclick={() => preview()}>Cancel</button>
          <button
            class="primary"
            disabled={blocked || !!selectionBlock}
            onclick={() => change('select', draft)}
          >
            <Icon name={selecting ? 'spinner' : 'check'} />Apply change
          </button>
        </div>
        {#if !panel && listing.retry}
          <div class="save-bar-feedback">{@render feedback()}</div>
        {/if}
      </div>
    {/if}
    {#if panel}
      {@const dialog = { path, catalogue, blocked, writing, feedback, close }}
      {#if panel.kind === 'upload'}
        <DeferredPanel
          active
          label="Upload saves"
          load={() => import('./Upload.svelte')}
          dialog={{ onclose: close }}
        >
          {#snippet children(Upload)}
            <Upload {...dialog} {run} refresh={invalidate} refreshing={listing.loading} />
          {/snippet}
        </DeferredPanel>
      {:else if detail}
        <Details
          {...dialog}
          current={view.current}
          row={detail.row}
          terrain={detail.terrain}
          downloadOnly={panel.kind === 'download'}
          {selectionBlock}
          {change}
        />
      {/if}
    {/if}
  {:else if listing.loading}
    <p class="panel muted" role="status">Loading saves…</p>
  {/if}
</div>

<style>
  .saves {
    display: grid;
    gap: 12px;
    grid-template-columns: minmax(0, 1fr);
    --control-height: 44px;
    --save-current: color-mix(in srgb, var(--mod-positive) 80%, white);
    --save-pending: var(--mod-accent-text);
    --save-tint: var(--mod-accent-text);
  }
  .save-bar {
    border-color: var(--mod-accent-border);
    background: var(--mod-card-2);
    font-size: 0.8rem;
  }
  .save-bar > :global(.targets) {
    max-height: 28dvh;
    overflow-y: auto;
  }
  @media (max-width: 640px) {
    .save-bar > :global(.targets) {
      flex-basis: 100%;
    }
    .save-bar > .save-bar-actions {
      flex-basis: 100%;
      border-width: 1px 0 0;
    }
  }
</style>
