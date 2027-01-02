<script lang="ts">
  import { usePortalClock } from '../../portal-clock';
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import { offered, type InstancePath } from '../api';
  import {
    selectable,
    displayName,
    downloadUrl,
    fullName,
    quantity,
    rowType,
    type Listing,
    type Panel,
    type Row,
  } from './catalogue';

  const clock = usePortalClock();
  let {
    catalogue,
    view,
    path,
    blocked,
    writing,
    selectionBlock,
    proposed,
    refreshing,
    refresh,
    open,
    preview,
  }: Listing & {
    path: InstancePath;
    blocked: boolean;
    writing: boolean;
    selectionBlock?: string;
    proposed?: string;
    refreshing: boolean;
    refresh: () => void;
    open: (panel: Panel) => void;
    preview: (row: Row) => void;
  } = $props();

  const format = $derived(catalogue.policy.format);
  const selectionReason = $derived(
    selectionBlock && catalogue.rows.some((row) => offered(row, 'select'))
      ? selectionBlock
      : catalogue.rows.find((row) => row.disabled.select)?.disabled.select,
  );
  const tones = [
    'var(--mod-accent-text)',
    'color-mix(in srgb, var(--mod-positive), var(--mod-info))',
    'var(--mod-warning)',
    'var(--mod-info)',
  ];
</script>

{#snippet controls()}
  <div class="action-group">
    <button disabled={blocked} aria-label="Refresh catalogue" onclick={refresh}>
      <Icon name={refreshing ? 'spinner' : 'refresh'} /><span class="wide">Refresh</span>
    </button>
    {#if catalogue.upload_allowed || catalogue.upload_disabled}
      <button
        class="primary"
        disabled={blocked || !catalogue.upload_allowed}
        data-tooltip={catalogue.upload_disabled ?? undefined}
        onclick={() => open({ kind: 'upload' })}><Icon name="upload" />Upload</button
      >
    {/if}
  </div>
{/snippet}

{#if !view.single}
  <div class="toolbar">
    <div class="summary">
      <strong
        ><Icon name="disk" />{catalogue.status === 'ready' ? view.summary : 'Live saves'}</strong
      >
      {#if view.grouped}<span>{view.grouped}</span>{/if}
      {#if view.size !== null && view.groups.length}
        <span class:wide={!!view.grouped}>{bytes(view.size)}</span>
      {/if}
    </div>
    {@render controls()}
  </div>
{/if}
{#if catalogue.status === 'ready'}
  {@const liveDownload =
    catalogue.running && format !== 'live' && catalogue.policy.download_while_running}
  {#if catalogue.upload_disabled || liveDownload}
    <div class="notice">
      {catalogue.upload_disabled ?? ''}
      {#if liveDownload}
        Files can change during a live download.
      {/if}
    </div>
  {/if}
  {#if selectionReason}<div class="notice warning">{selectionReason}</div>{/if}
{/if}

{#each view.groups as group, index (group.name)}
  {@const { terrain, size, items } = group}
  <section aria-label={group.name} style:--save-tint={tones[index % tones.length]}>
    <header>
      <div class="heading">
        <Icon name={group.icon} />
        <div>
          <h3>{group.name}</h3>
          <span class:wide={!view.single}>
            {quantity(items.length, group.unit)}{view.single && size !== null
              ? ' · ' + bytes(size)
              : ''}
          </span>
        </div>
      </div>
      {#if view.single}
        {@render controls()}
      {:else if terrain}
        <button
          class="terrain"
          disabled={writing}
          aria-label={'Manage ' + fullName(terrain)}
          onclick={() => open({ kind: 'details', id: terrain.id })}
        >
          <Icon name="mountains" /><span>Terrain <small>{bytes(terrain.size_bytes)}</small></span
          ><Icon name="chevron-down" />
        </button>
      {:else if !view.grouped && size !== null}
        <span class="size"><Icon name="disk" />{bytes(size)}</span>
      {/if}
    </header>
    {#each items as { row, modified } (row.id)}
      {@const label = fullName(row)}
      {@const sizeText = row.size_bytes === null ? null : bytes(row.size_bytes)}
      {@const pending = proposed === row.id}
      {@const canSelect = selectable(row, selectionBlock)}
      {@const details = () => open({ kind: 'details', id: row.id })}
      {@const reason = row.warning || row.disabled.download}
      {@const title = (canSelect ? 'Preview next start with ' : 'Details for ') + label}
      <div class="entry" class:current={row.configured} class:pending>
        <div class="row">
          <button
            class="choose"
            data-tooltip={title}
            aria-label={title}
            aria-pressed={canSelect ? pending : undefined}
            disabled={writing || (blocked && canSelect)}
            onclick={() => (canSelect ? preview(row) : details())}
          >
            <Icon
              name={row.configured || pending
                ? 'radio'
                : canSelect
                  ? 'circle'
                  : rowType(row, format).icon}
            />
            <span class="identity">
              <strong>{displayName(row)}</strong>
              <small>
                <time datetime={row.modified_at}>{clock().dateTime(modified)}</time>
                {#if sizeText !== null}<span class="narrow"> · {sizeText}</span>{/if}
              </small>
            </span>
            {#if row.configured || pending}
              <span class="state">
                {#if row.configured}<Icon name="marker" />Next start{:else}Pending{/if}
              </span>
            {/if}
            {#if sizeText !== null}<span class="wide">{sizeText}</span>{/if}
          </button>
          <div class="action-group">
            {#if offered(row, 'download')}
              {@const downloadTitle = 'Download ' + label}
              {@const canDownload = row.actions.includes('download')}
              {#if terrain || !canDownload}
                <button
                  class="download"
                  aria-label={downloadTitle}
                  data-tooltip={row.disabled.download ?? downloadTitle}
                  disabled={blocked || !canDownload}
                  onclick={() => open({ kind: 'download', id: row.id })}
                >
                  <Icon name="download" />
                </button>
              {:else}
                {@const href = downloadUrl(path, row)}
                <a
                  class="download"
                  aria-label={downloadTitle}
                  aria-disabled={blocked}
                  href={blocked ? undefined : href}
                  download><Icon name="download" /></a
                >
              {/if}
            {/if}
            <button disabled={writing} aria-label={'Manage ' + label} onclick={details}
              ><Icon name="more" /></button
            >
          </div>
        </div>
      </div>
      {#if reason}<div class="notice warning"><Icon name="alert" />{reason}</div>{/if}
    {/each}
  </section>
{:else}
  <section class="empty">
    {#if catalogue.status === 'stopped'}
      <h3>Server stopped</h3>
      Start the server to access live saves.
    {:else if catalogue.status === 'unavailable'}
      <h3>Save API unavailable</h3>
      Refresh when the server’s save API is reachable.
    {:else}
      <h3>No saves yet</h3>
      {catalogue.upload_allowed ? 'Upload a save to add it here.' : 'This instance has no saves.'}
    {/if}
  </section>
{/each}

<style>
  section,
  .toolbar {
    background: var(--mod-card);
    border: 1px solid var(--mod-border);
    font-size: 0.75rem;
  }
  .toolbar,
  header,
  .row {
    display: flex;
    align-items: stretch;
  }
  .toolbar {
    min-height: 46px;
  }
  .heading,
  .summary,
  .summary strong,
  .size,
  .state,
  .notice {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .summary,
  .heading {
    flex: 1;
    min-width: 0;
    padding: 10px 13px;
  }
  .summary {
    flex-wrap: wrap;
    color: var(--mod-muted);
  }
  .summary strong {
    color: var(--mod-text);
    font-size: 0.875rem;
    font-weight: 600;
  }
  .summary span::before {
    content: '·';
    margin-inline-end: 8px;
  }
  .action-group,
  .terrain,
  .size {
    border: 0;
    border-inline-start: 1px solid var(--mod-border);
    flex-wrap: nowrap;
  }
  .action-group {
    flex-shrink: 0;
  }
  header {
    min-height: 51px;
    background: linear-gradient(
      105deg,
      color-mix(in srgb, var(--save-tint) 11%, var(--mod-card)),
      var(--mod-card-2) 90%
    );
  }
  header :global(.icon) {
    color: var(--save-tint);
  }
  .heading {
    gap: 10px;
  }
  .heading > :global(.icon) {
    width: 20px;
    height: 20px;
  }
  .heading > div {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 2px 10px;
  }
  h3 {
    margin: 0;
    color: var(--mod-text);
    font-size: 1rem;
    line-height: 1.3;
  }
  .heading span,
  .size,
  .terrain small {
    color: color-mix(in srgb, var(--mod-muted), var(--mod-text));
    font-weight: 500;
  }
  .terrain,
  .size {
    background: transparent;
    padding-inline: 13px;
    font-size: 0.75rem;
  }
  .terrain small {
    margin-inline-start: 6px;
  }
  .terrain :global(.icon:last-child) {
    width: 12px;
    transform: rotate(-90deg);
    color: var(--mod-muted);
  }
  .terrain:focus-visible,
  .choose:focus-visible {
    outline-offset: -3px;
  }
  .entry {
    min-height: 61px;
    --state: var(--mod-muted);
    font-variant-numeric: tabular-nums;
  }
  .row {
    min-height: inherit;
    border-top: 1px solid var(--mod-border);
  }
  /* Use separate layout boxes so mobile row heights aren't reused on desktop. */
  @media screen and (width > 600px) {
    .entry {
      content-visibility: auto;
    }
  }
  .entry.current {
    --state: var(--save-current);
  }
  .entry.pending {
    --state: var(--save-pending);
  }
  .entry:is(.pending, .current) {
    background: color-mix(in srgb, var(--state) 5%, var(--mod-card));
    box-shadow: inset 3px 0 var(--state);
  }
  .entry .action-group > * {
    width: 44px;
    color: var(--mod-muted);
  }
  .entry .action-group > .download {
    color: var(--mod-accent-text);
  }
  .download[aria-disabled='true'] {
    opacity: 0.45;
    pointer-events: none;
  }
  .choose {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto auto;
    justify-content: start;
    flex: 1;
    gap: 12px;
    padding: 9px 12px;
    min-width: 0;
    text-align: left;
    background: transparent;
    font-size: 0.75rem;
    font-weight: 500;
    white-space: normal;
    overflow-wrap: anywhere;
    border: 0;
  }
  .choose:hover:enabled {
    background: var(--mod-accent-wash);
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  .choose > .wide {
    grid-column: 4;
  }
  .choose > :global(.icon),
  .state {
    color: var(--state);
  }
  .state {
    font-weight: 700;
    gap: 5px;
  }
  .identity {
    display: grid;
    gap: 2px;
  }
  .identity strong {
    font-size: 0.875rem;
    font-weight: 600;
  }
  small {
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .narrow {
    display: none;
  }
  .empty {
    padding: 28px;
    text-align: center;
    color: var(--mod-muted);
  }
  .empty h3 {
    margin-bottom: 5px;
  }
  section .notice {
    padding: 8px 12px;
    border-top: 1px solid var(--mod-border);
  }
  @media (max-width: 600px) {
    @media screen {
      .row {
        content-visibility: auto;
      }
    }
    .wide,
    .summary :global(.icon),
    .terrain :global(.icon:first-child) {
      display: none;
    }
    .narrow {
      display: inline;
    }
    header {
      min-height: 45px;
    }
    .heading,
    .summary,
    .terrain,
    .size {
      padding: 6px 9px;
      gap: 6px;
    }
    .heading > :global(.icon) {
      width: 16px;
      height: 16px;
    }
    .heading > div {
      display: grid;
    }
    .heading span,
    small,
    .summary span,
    .size {
      font-size: 0.6875rem;
    }
    .summary span::before {
      content: none;
    }
    h3,
    .identity strong,
    .summary strong {
      font-size: 0.8125rem;
    }
    .terrain small {
      display: block;
      margin: 0;
    }
    .choose {
      grid-template-columns: auto minmax(0, 1fr);
      gap: 2px 8px;
      padding: 7px 9px;
    }
    .choose > :global(.icon) {
      grid-row: 1/3;
    }
    .state {
      grid-column: 2;
    }
    .action-group > button {
      padding-inline: 9px;
      min-width: 44px;
    }
  }
</style>
