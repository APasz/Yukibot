<script lang="ts">
  import { onDestroy, tick, untrack } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import { validateModFeed } from '../../../generated/mod-feed-validator';
  import { api, ApiError, errorMessage } from '../../api';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { livePanel, requirePanelViewer } from '../../live-panel.svelte';
  import { notificationsFor, truncateMessage, useRecovery } from '../../notifications';
  import { minimumPageSize, pageSizeOptions, type AppSettingsPageSize } from '../../user-settings';
  import { modsPath, offered, workspaceEvents, type InstancePath } from '../api';
  import { result } from '../requests';
  import type { Runtime } from '../model';
  import { checkPosition, checkSequence, updateChecks, type UpdateChecks } from './factorio';
  import OverflowActions, { type ToolbarAction } from '../OverflowActions.svelte';
  import FactorioDrawer from './FactorioDrawer.svelte';
  import { download, type Run } from './requests';
  import {
    indexCatalogue,
    modTitle,
    orderedMods,
    visibleMods,
    selectionAllowed,
    summary,
    operations,
    orders,
    policies,
    placements,
    type Batch,
    type Editor,
    type Catalogue,
    type Filter,
    type Operation,
    type Order,
    type Origin,
    type Row,
    type RowAction,
    type Schema,
  } from './catalogue';
  import ModTable from './ModTable.svelte';
  import { metadataNotices } from './metadataNotices';
  import MetadataDialog from './MetadataDialog.svelte';
  import { editableMetadata } from './metadata';
  import { LauncherDraft } from './launcherDraft.svelte';
  import ModEditor from './ModEditor.svelte';
  import ModList from './ModList.svelte';
  import Upload from './Upload.svelte';
  import Packs from './Packs.svelte';

  let {
    path,
    runtime,
    active,
    unavailable,
    userId,
    defaultPageSize,
  }: {
    path: InstancePath;
    runtime: Runtime;
    active: boolean;
    unavailable: boolean;
    userId: string;
    defaultPageSize: AppSettingsPageSize;
  } = $props();

  type Panel =
    | { kind: 'portal'; row?: Row; review: boolean }
    | { kind: 'metadata'; ids?: string[] }
    | { kind: 'editor'; mode: Editor; row: Row; draft: LauncherDraft }
    | { kind: 'confirm'; action: Batch; rows: Row[] }
    | { kind: 'packs' | 'upload' | 'list' };
  type Review = Panel & { catalogue: Catalogue };
  const titles = {
    properties: 'Properties',
    notes: 'Notes',
    requirement: 'Player requirement',
    packs: 'Mod packs',
    upload: 'Install mods',
    list: 'Mod list',
  };
  const formId = $props.id();
  const selected = new SvelteSet<string>();
  const url = untrack(() => workspaceEvents(path, '/mods'));
  const center = untrack(() => notificationsFor(userId));
  const notices = untrack(() => metadataNotices(center, path));
  let catalogue = $state.raw<Catalogue>();
  let reportedProgress = $state.raw<Schema['ModProgress'] | null>(null);
  let displayedCheck = $state.raw<Schema['ModProgress']>();
  let sequence: ReturnType<typeof checkSequence> | undefined;
  const progress = $derived(displayedCheck ?? reportedProgress);
  let panel = $state.raw<Review>();
  let stopReason = $state('');
  let connected = $state(false);
  let busy = $state(false);
  let error = $state('');
  let selecting = $state(false);
  let checks = $state.raw<UpdateChecks>();
  let outcomes = $state.raw<{ title: string; outcome: Schema['ModOutcome'] }[]>([]);
  let search = $state('');
  let filter = $state<Filter | 'review'>('all');
  let origin = $state<Origin>('all');
  let order = $state<Order>('source');
  let pageSize = $state(untrack(() => defaultPageSize));
  let page = $state(0);
  let table = $state<HTMLDivElement>();
  let barHeight = $state(0);

  const blocked = $derived(!connected || unavailable || busy || !!progress);
  const stale = $derived(panel && panel.catalogue.revision !== catalogue?.revision);
  const rows = $derived(catalogue?.mods ?? []);
  const sources = $derived(catalogue?.sources ?? []);
  const exported = $derived(sources.length === 1 && sources[0]?.source === 'scs_server_packages');
  const workshopOnly = $derived(sources.length === 1 && sources[0]?.source === 'steam_workshop');
  const hasPack = $derived(!!catalogue?.capabilities.supports_client_pack);
  const items = $derived(indexCatalogue(rows));
  const counts = $derived(summary(rows));
  const steam = $derived(exported ? items.filter((item) => item.workshop).length : 0);
  const ordered = $derived(orderedMods(items, exported ? 'source' : order));
  const matches = $derived(
    visibleMods(ordered, search, filter === 'review' ? 'all' : filter, origin),
  );
  const visible = $derived(
    filter === 'review' && checks
      ? matches.filter(({ row }) => {
          const check = checks?.rows.get(row.id);
          return check && check.status !== 'current';
        })
      : matches,
  );
  const limit = $derived(pageSize === 'all' ? Math.max(1, visible.length) : pageSize);
  const last = $derived(Math.max(0, Math.ceil(visible.length / limit) - 1));
  const start = $derived(Math.min(last, page) * limit);
  const current = $derived(visible.slice(start, start + limit));
  const selectedPage = $derived(
    current.length > 0 && current.every(({ row }) => selected.has(row.id)),
  );
  const picks = $derived(selected.size ? rows.filter((row) => selected.has(row.id)) : []);
  const multi = $derived(
    (Object.keys(operations) as Operation[]).filter((action) =>
      rows.some((row) => offered(row, action)),
    ),
  );
  const checkable = $derived(rows.filter((row) => row.actions.includes('check_update')));

  const hasMetadata = $derived(
    !!catalogue?.capabilities.launcher_metadata_providers.length && rows.some(editableMetadata),
  );

  const toolbar = $derived.by((): ToolbarAction[] => {
    if (!catalogue) return [];
    const metadata: ToolbarAction[] = hasMetadata
      ? [
          {
            label: 'Launcher metadata',
            icon: 'link',
            disabled: blocked || (selecting && (!picks.length || !picks.every(editableMetadata))),
            run: () =>
              show({ kind: 'metadata', ids: selecting ? picks.map((row) => row.id) : undefined }),
          },
        ]
      : [];
    if (selecting) {
      return [
        {
          label: selectedPage ? 'Clear page' : 'Select page',
          placement: 'priority',
          disabled: !current.length || busy,
          run: togglePage,
        },
        ...metadata,
        ...multi.map((action): ToolbarAction => ({
          label: operations[action],
          tone: action === 'delete' ? 'danger' : undefined,
          disabled: blocked || !selectionAllowed(picks, action),
          run: () => perform(action, picks),
        })),
        {
          label: 'Cancel',
          placement: 'priority',
          disabled: busy,
          run: () => {
            selecting = false;
            selected.clear();
          },
        },
      ];
    }
    const actions: ToolbarAction[] = [];
    if (multi.length)
      actions.push({
        label: 'Select',
        icon: 'checklist',
        placement: 'priority',
        disabled: blocked,
        run: () => (selecting = true),
      });
    actions.push({
      label: 'Mod list',
      icon: 'document',
      disabled: blocked,
      run: () => show({ kind: 'list' }),
    });
    actions.push(...metadata);
    if (checkable.length)
      actions.push({
        label: 'Check updates',
        icon: 'refresh',
        placement: 'priority',
        disabled: blocked,
        run: () => perform('check_update', checkable),
      });
    if (hasPack || catalogue.can_download_private_packs)
      actions.push({
        label: hasPack ? 'Client pack' : 'Packs',
        icon: 'package',
        disabled: blocked,
        placement: hasPack ? undefined : 'overflow',
        run: () => show({ kind: 'packs' }),
      });
    const portal = catalogue.can_use_mod_portal;
    if (portal || catalogue.upload_limits)
      actions.push({
        label: 'Install',
        icon: 'plus',
        tone: 'primary',
        placement: 'priority',
        disabled: blocked,
        run: () => show(portal ? { kind: 'portal', review: false } : { kind: 'upload' }),
      });
    return actions;
  });

  function setChecks(next?: UpdateChecks) {
    checks = next;
    if (filter === 'review' && !next?.needsReview) {
      filter = 'all';
      page = 0;
    }
  }

  function clearCheck() {
    sequence?.cancel();
    sequence = undefined;
    displayedCheck = undefined;
  }

  onDestroy(clearCheck);

  function receive(value: unknown) {
    if (!validateModFeed(value)) throw new Error('Invalid mod catalogue.');
    requirePanelViewer(userId, value.user_id);
    reportedProgress = value.progress;
    if (reportedProgress) sequence?.report(reportedProgress);
    if (value.catalogue) {
      catalogue = value.catalogue;
      if (panel?.kind === 'metadata' && !hasMetadata) close();
      if (checks && checks.revision !== catalogue.revision) setChecks();
      if (selected.size) {
        const ids = new Set(value.catalogue.mods.map((row) => row.id));
        for (const id of selected) if (!ids.has(id)) selected.delete(id);
      }
    }
    connected = true;
    return value.heartbeat_seconds;
  }

  const stream = livePanel(() => active && !unavailable, {
    ...useRecovery().stream('Mods'),
    url,
    denied: 'You no longer have access to these mods.',
    async prepare(signal) {
      const feed = result(
        await api.GET(`${modsPath}/catalogue`, {
          params: { path, query: { known: catalogue?.revision } },
          signal,
        }),
      );
      signal.throwIfAborted();
      const seconds = receive(feed);
      if (catalogue) url.searchParams.set('known', catalogue.revision);
      else url.searchParams.delete('known');
      return seconds;
    },
    receive,
    onDisconnect() {
      connected = false;
    },
    onStop(message) {
      catalogue = undefined;
      setChecks();
      reportedProgress = null;
      clearCheck();
      error = '';
      panel = undefined;
      stopReason = message;
      selected.clear();
      outcomes = [];
    },
  });

  function reload() {
    if (!active || unavailable) return;
    stream.pause();
    stream.resume();
  }

  function show(next: Panel) {
    if (!catalogue || blocked) return;
    error = '';
    panel = { ...next, catalogue };
  }

  function close() {
    panel = undefined;
    error = '';
  }

  const run: Run = async (request, options) => {
    if (blocked || stale) return;
    busy = true;
    error = '';
    try {
      const message = await request();
      if (stopReason) return;
      if (message) center.notify({ message: truncateMessage(message), tone: 'positive' });
      if (options?.pending?.()) return;
      close();
      if (options?.refresh !== false) reload();
    } catch (cause) {
      if (stopReason) return;
      const message = errorMessage(cause);
      const outdated = cause instanceof ApiError && cause.status === 412;
      if (outdated && panel?.kind === 'editor' && panel.draft.previewId) {
        panel.draft.expired = true;
        notices.notify({ tone: 'warning', message });
      } else if (
        panel &&
        cause instanceof ApiError &&
        [400, 409, 410, 412, 422].includes(cause.status)
      )
        error = message;
      else center.notify({ tone: 'negative', message: truncateMessage(message) });
      if (outdated) reload();
    } finally {
      clearCheck();
      busy = false;
    }
  };

  function togglePage() {
    const adding = !selectedPage;
    for (const { row } of current) {
      if (adding) selected.add(row.id);
      else selected.delete(row.id);
    }
  }

  async function changePage(index: number) {
    page = Math.floor(index / limit);
    await tick();
    if (!table) return;
    if (
      table.getBoundingClientRect().top < parseFloat(getComputedStyle(table).scrollMarginBlockStart)
    ) {
      table.scrollIntoView({ block: 'start' });
    }
  }

  function batch(action: Batch, targets: Row[], revision: string) {
    void run(async () => {
      if (action === 'check_update') {
        sequence = checkSequence(targets.map(modTitle), (step) => (displayedCheck = step));
      }
      const { results } = result(
        await api.POST(`${modsPath}/batch`, {
          params: { path },
          body: { revision, action, ids: targets.map((row) => row.id) },
        }),
      );
      if (stopReason) return;
      if (action === 'check_update') {
        await sequence?.finish();
        if (!sequence) return;
        // The shared feed can still hold an earlier snapshot when the local check ends.
        if (reportedProgress?.action === 'check_update') reportedProgress = null;
        outcomes = [];
        if (revision === catalogue?.revision) {
          const updated = updateChecks(revision, results, checks);
          setChecks(updated.checks);
          center.notify(updated.notice);
        }
        return;
      }
      const names = new Map(targets.map((row) => [row.id, row.friendly]));
      outcomes = results.map((outcome) => ({ outcome, title: names.get(outcome.id) ?? 'Mod' }));
      for (const outcome of results) if (outcome.success) selected.delete(outcome.id);
      selecting = !!selected.size;
    });
  }

  function perform(action: Operation, targets: Row[]) {
    if (!catalogue || blocked || !selectionAllowed(targets, action)) return;
    const revision = catalogue.revision;
    if (action === 'download') {
      void run(() => download(path, { revision, ids: targets.map((row) => row.id) }), {
        refresh: false,
      });
    } else if (action === 'check_update') batch(action, targets, revision);
    else show({ kind: 'confirm', action, rows: targets });
  }

  function act(action: RowAction, row: Row) {
    if (action === 'properties' || action === 'notes' || action === 'requirement')
      show({ kind: 'editor', mode: action, row, draft: new LauncherDraft() });
    else if (action === 'versions' || action === 'review')
      show({ kind: 'portal', row, review: action === 'review' });
    else perform(action, [row]);
  }

  function refresh() {
    if (!catalogue?.can_refresh) return reload();
    void run(async () => {
      for (const { source } of sources) {
        if (origin !== 'all' && origin !== 'workshop' && origin !== 'manual' && source !== origin)
          continue;
        result(
          await api.POST(`${modsPath}/sources/{source}/refresh`, {
            params: { path: { ...path, source } },
          }),
        );
      }
      return 'Mod catalogue refreshed.';
    });
  }
</script>

{#snippet activity()}
  <strong class="activity">
    <Icon name="spinner" spin />
    {#if progress?.action === 'check_update'}
      Checking {checkPosition(progress)}{progress.current_name ? ':' : ''}
      {#if progress.current_name}<span title={progress.current_name}>{progress.current_name}</span
        >{/if}
    {:else if progress}
      <span>{progress.action.replaceAll('_', ' ')}</span>
      {progress.completed} of {progress.total}
    {:else}Working…{/if}
  </strong>
{/snippet}

<div class="mods">
  {#if !catalogue}
    <div class="panel summary" role="status">
      {#if progress}{@render activity()}{:else}{stopReason || 'Loading mods…'}{/if}
    </div>
  {:else}
    <div class="bar panel" class:selecting bind:offsetHeight={barHeight}>
      <div class="summary" role="status">
        {#if progress || (busy && !panel)}{@render activity()}{/if}
        {#if selecting}
          <strong><Icon name="checklist" />{picks.length} selected</strong>
        {:else if exported}
          <strong><Icon name="package" />{rows.length} packages</strong>
          {#if steam}<span>{steam} Workshop</span>{/if}
          {#if rows.length > steam}<span>{rows.length - steam} manual</span>{/if}
        {:else}
          {@const all = counts.server_enabled === rows.length && rows.length > 0}
          <strong
            ><Icon name="package" />{rows.length}
            {all ? 'enabled ' : ''}{rows.length === 1 ? 'mod' : 'mods'}</strong
          >
          {#if !all && counts.server_enabled}<span>{counts.server_enabled} enabled</span>{/if}
          {#if counts.client_only}<span class="client">{counts.client_only} client only</span>{/if}
          {#if counts.server_disabled}<span class="off">{counts.server_disabled} disabled</span
            >{/if}
        {/if}
      </div>
      <OverflowActions actions={toolbar} label="More mod actions" {active} />
    </div>
    {#each sources as source}
      {#if source.warning || !source.healthy || source.using_cached_entries}
        <div role="status" class="notice warning">
          {source.label} · {source.warning || 'Source unavailable.'}
          {source.using_cached_entries ? 'Showing cached entries.' : ''}
        </div>
      {/if}
    {/each}
    {#if outcomes.length}
      {@const failed = outcomes.filter((item) => !item.outcome.success).length}
      <div class="results panel">
        <details open={!!failed}>
          <summary>{outcomes.length - failed} of {outcomes.length} succeeded</summary>
          {#each outcomes as { outcome, title } (outcome.id)}
            <div class:off={!outcome.success}>
              {#if !outcome.success}{title} ·
              {/if}{outcome.message}
            </div>
          {/each}
        </details>
        <button aria-label="Dismiss results" onclick={() => (outcomes = [])}
          ><Icon name="close" /></button
        >
      </div>
    {/if}
    <div class="toolbar panel">
      <label
        ><Icon name="search" /><input
          type="search"
          aria-label="Search mods"
          placeholder={exported ? 'Package or Workshop ID' : 'Search mods or files'}
          bind:value={search}
          oninput={() => (page = 0)}
        /></label
      >
      {#if sources.length > 1}
        <select aria-label="Source" bind:value={origin} onchange={() => (page = 0)}>
          <option value="all">All sources</option>
          {#each sources as source}<option value={source.source}>{source.label}</option>{/each}
        </select>
      {/if}
      <select aria-label="Filter mods" bind:value={filter} onchange={() => (page = 0)}>
        <option value="all">{exported ? 'All packages' : 'All mods'}</option>
        {#if checks?.needsReview}<option value="review">Needs review ({checks.needsReview})</option
          >{/if}
        {#if !exported}
          {#each Object.entries(placements) as [key, label]}
            {#if key !== 'client_only' || counts.client_only || catalogue.capabilities.supports_client_only}<option
                value={key}>{label}</option
              >{/if}
          {/each}
          <option value="notes">With notes</option>
          {#if catalogue.capabilities.supports_raw_download}<option value="blocked"
              >Download blocked</option
            >{/if}
        {/if}
        {#if hasPack || exported || workshopOnly}
          {#each Object.entries(policies) as [key, label]}
            {#if hasPack || key === 'required' || key === 'optional'}<option value={key}
                >{label}</option
              >{/if}
          {/each}
        {/if}
      </select>
      {#if exported}
        <select aria-label="Source" bind:value={origin} onchange={() => (page = 0)}>
          <option value="all">All sources</option><option value="workshop">Steam Workshop</option
          ><option value="manual">Manual mods</option>
        </select>
      {:else}
        <select aria-label="Order" bind:value={order} onchange={() => (page = 0)}>
          {#each Object.entries(orders) as [key, label]}
            {#if !workshopOnly || !['largest', 'smallest'].includes(key)}<option value={key}
                >{label}</option
              >{/if}
          {/each}
        </select>
      {/if}
      <button disabled={blocked} aria-label="Refresh mods" title="Refresh mods" onclick={refresh}
        ><Icon name="refresh" /></button
      >
    </div>
    <div
      class="listing panel"
      bind:this={table}
      style:--bar-height={`${selecting ? barHeight : 0}px`}
    >
      {#if current.length}
        <ModTable
          items={current}
          {checks}
          portal={catalogue.can_use_mod_portal}
          pack={hasPack}
          {exported}
          {workshopOnly}
          selection={selecting ? selected : null}
          disabled={blocked}
          {act}
        />
        <div class="pages">
          <span aria-live="polite">{start + 1}–{start + current.length} of {visible.length}</span>
          {#if visible.length > minimumPageSize}
            <select
              aria-label="Rows per page"
              bind:value={
                () => pageSize,
                (size) => {
                  const index = start;
                  pageSize = size;
                  void changePage(index);
                }
              }
            >
              {#each pageSizeOptions as { size, label }}<option value={size}>{label}</option>{/each}
            </select>
          {/if}
          {#if last}
            <button
              aria-label="Previous page"
              disabled={!start}
              onclick={() => changePage(start - limit)}><Icon name="arrow-left" /></button
            >
            <button
              aria-label="Next page"
              disabled={start + limit >= visible.length}
              onclick={() => changePage(start + limit)}><Icon name="arrow-right" /></button
            >
          {/if}
        </div>
      {:else}
        <div class="empty">
          {#if rows.length}No matching mods. <button
              onclick={() => {
                origin = 'all';
                filter = 'all';
                search = '';
                page = 0;
              }}>Clear filters</button
            >
          {:else}No mods in this catalogue.{/if}
        </div>
      {/if}
    </div>
  {/if}
</div>

{#if panel?.kind === 'portal'}
  <FactorioDrawer
    {path}
    {runtime}
    revision={panel.catalogue.revision}
    limits={panel.catalogue.upload_limits}
    row={panel.row}
    review={panel.review}
    {blocked}
    stale={!!stale}
    onclose={close}
    {reload}
  />
{:else if panel?.kind === 'metadata' && catalogue && hasMetadata}
  <MetadataDialog
    {notices}
    {path}
    {active}
    {blocked}
    {pageSize}
    {reload}
    revision={catalogue.revision}
    ids={panel.ids}
    onclose={close}
  />
{:else if panel && panel.kind !== 'metadata'}
  {@const review = panel}
  <Dialog
    reserveNotifications={review.kind === 'editor' || review.kind === 'confirm'}
    titlePrefix={review.kind === 'editor' ? modTitle(review.row) : undefined}
    title={review.kind === 'editor'
      ? titles[review.mode]
      : review.kind === 'confirm'
        ? operations[review.action] + ' mods'
        : titles[review.kind]}
    {busy}
    layout={review.kind === 'upload' ? 'drawer' : 'modal'}
    flush
    outsideScrollbar={review.kind === 'list'}
    expandable
    closeOnBackdrop
    onclose={close}
  >
    {#if error}<div class="notice error" role="alert">{error}</div>{/if}
    {#if stale}<div class="notice warning" role="alert">
        The catalogue changed. Close this dialog and review the latest mods before retrying.
      </div>{/if}
    <fieldset disabled={blocked || stale}>
      {#if review.kind === 'editor'}
        <ModEditor
          {notices}
          {path}
          revision={review.catalogue.revision}
          draft={review.draft}
          {reload}
          mode={review.mode}
          row={review.row}
          capabilities={review.catalogue.capabilities}
          {formId}
          save={(change) =>
            run(
              async () =>
                result(
                  await api.PUT(`${modsPath}/edit`, {
                    params: { path },
                    body: { id: review.row.id, change, revision: review.catalogue.revision },
                  }),
                ).message,
            )}
        />
      {:else if review.kind === 'confirm'}
        <div class="confirm">
          <p>
            {operations[review.action]}
            {review.rows.length === 1 ? 'this mod' : `these ${review.rows.length} mods`}?
          </p>
          {#each review.rows as row}<div>
              {row.friendly}{row.name !== row.friendly ? ' · ' + row.name : ''}
            </div>{/each}
        </div>
      {:else if review.kind === 'upload'}
        <Upload {path} catalogue={review.catalogue} {run} />
      {:else if review.kind === 'packs'}
        <Packs {path} catalogue={review.catalogue} {run} disabled={blocked || !!stale} />
      {:else}
        <ModList {path} catalogue={review.catalogue} />
      {/if}
    </fieldset>
    {#snippet footer()}
      {#if review.kind === 'editor' || review.kind === 'confirm'}
        <div class="footer action-group">
          <button disabled={busy} onclick={close}>Cancel</button>
          {#if review.kind === 'confirm'}
            <button
              class:danger={review.action === 'delete'}
              disabled={blocked || stale}
              onclick={() => batch(review.action, review.rows, review.catalogue.revision)}
              >{operations[review.action]}</button
            >
          {:else}
            <button
              class="primary"
              type="submit"
              form={formId}
              disabled={blocked || stale || review.draft.blocked}><Icon name="save" />Save</button
            >
          {/if}
        </div>
      {/if}
    {/snippet}
  </Dialog>
{/if}

<style>
  .mods {
    display: grid;
    min-width: 0;
    grid-template-columns: minmax(0, 1fr);
    container: mods / inline-size;
    --below-tabs: calc(var(--pinned) + 52px);
  }
  .bar + .toolbar,
  .listing {
    border-top: 0;
  }
  .mods > :is(.notice, .results),
  .mods > :is(.notice, .results) + .toolbar {
    margin-top: var(--layout-gap);
  }
  .panel,
  .action-group,
  button,
  input,
  select,
  fieldset {
    min-width: 0;
    outline-offset: -2px;
  }
  .panel,
  fieldset {
    padding: 0;
  }
  fieldset {
    margin: 0;
    border: 0;
  }
  .bar,
  .pages,
  .results {
    display: flex;
    align-items: stretch;
    flex-wrap: wrap;
  }
  .bar.selecting {
    position: sticky;
    top: var(--below-tabs);
    z-index: 2;
  }
  .summary,
  .pages span {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    padding: 7px 12px;
    flex: 1;
    color: var(--mod-muted);
    font-size: 0.78rem;
  }
  .summary {
    position: relative;
    flex: 0 0 min(36%, 26rem);
    min-width: 0;
  }
  /* Keep the counts in flow so even a wrapped summary retains its height. */
  .bar .summary:has(.activity) > :not(.activity) {
    visibility: hidden;
  }
  .bar .activity {
    position: absolute;
    inset: 0;
    padding: inherit;
  }
  .activity {
    min-width: 0;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
  .activity span {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .summary strong {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    color: var(--mod-text);
    font-size: 0.875rem;
  }
  .summary > span::before {
    content: '·';
    margin-right: 7px;
    color: var(--mod-muted);
  }
  .summary .client {
    color: var(--mod-info);
  }
  .off {
    color: var(--mod-warning);
  }
  .action-group {
    border: 0;
    border-left: 1px solid var(--mod-border);
  }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 1px;
    background: var(--mod-border);
  }
  .toolbar label {
    display: flex;
    align-items: center;
    background: var(--mod-card);
    padding-left: 12px;
    flex: 5 1 15rem;
    gap: 0;
    min-width: 0;
  }
  .toolbar input,
  .toolbar select,
  .toolbar button {
    background: var(--mod-card);
    border: 0;
    width: 0;
  }
  .toolbar input {
    flex: 1;
  }
  .toolbar select {
    flex: 1 1 8rem;
  }
  .toolbar button {
    flex: 0 0 44px;
    padding: 0;
  }
  .listing {
    scroll-margin-block-start: calc(var(--below-tabs) + var(--bar-height));
  }
  .empty,
  .confirm {
    padding: var(--panel-padding);
    font-size: 0.85rem;
  }
  .results details {
    flex: 1;
    padding: 9px 12px;
    border: 0;
  }
  .results button {
    border: 0;
  }
  .pages {
    border-top: 1px solid var(--mod-border);
    background: var(--mod-card-2);
    color: var(--mod-muted);
  }
  .pages span {
    font-variant-numeric: tabular-nums;
  }
  .pages button,
  .pages select {
    background: transparent;
    border: 0;
    color: inherit;
    font-size: 0.76rem;
    width: auto;
  }
  .footer {
    border-top: 1px solid var(--mod-border);
    justify-content: end;
  }
  .footer button {
    flex: 0 0 104px;
  }
  @container mods (max-width:710px) {
    .toolbar label {
      order: -2;
      flex-basis: calc(100% - 45px);
    }
    .toolbar button {
      order: -1;
    }
    .toolbar select {
      flex: 1 1 30%;
      padding-inline: 6px;
      font-size: 0.8rem;
    }
  }
  @container mods (width < 560px) {
    .summary {
      flex-basis: 100%;
      padding-block: 10px;
    }
  }
</style>
