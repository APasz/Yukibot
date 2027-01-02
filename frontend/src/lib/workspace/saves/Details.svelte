<script lang="ts">
  import { usePortalClock } from '../../portal-clock';
  import ToggleRail from '../../ToggleRail.svelte';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import { offered } from '../api';
  import {
    selectable,
    displayName,
    downloadUrl,
    fullName,
    rowType,
    totalSize,
    type DialogProps,
    type Change,
    type Row,
  } from './catalogue';
  import Targets from './Targets.svelte';

  const clock = usePortalClock();
  let {
    path,
    catalogue,
    row,
    terrain,
    current,
    downloadOnly,
    selectionBlock,
    change,
    blocked,
    writing,
    feedback,
    close,
  }: DialogProps & {
    row: Row;
    terrain?: Row;
    current?: Row;
    downloadOnly: boolean;
    selectionBlock?: string;
    change: (action: Change, row: Row) => void;
  } = $props();

  let portable = $state(true);
  let confirm = $state<Change>();
  const type = $derived(rowType(row, catalogue.policy.format));
  const title = $derived.by(() => {
    if (confirm === 'select') return 'Use on next start?';
    if (confirm === 'delete') return row.kind === 'terrain' ? 'Delete terrain?' : 'Delete save?';
    return downloadOnly ? 'Download save' : type.label;
  });
  const size = $derived(portable && terrain ? totalSize([row, terrain]) : row.size_bytes);
  const canSelect = $derived(selectable(row, selectionBlock));
  const reasons = $derived(
    new Set([
      row.warning,
      row.disabled.download,
      !downloadOnly && row.disabled.delete,
      !downloadOnly && row.disabled.select,
      !downloadOnly && offered(row, 'select') && selectionBlock,
    ]),
  );
</script>

<Dialog {title} busy={writing} onclose={close} flush>
  {#if confirm}
    {@const action = confirm}
    {@const allowed = action === 'select' ? canSelect : row.actions.includes(action)}
    {#if action === 'select'}
      <Targets {current} proposed={row} />
      <p>This updates Settings. The server will use this save the next time it starts.</p>
    {:else}
      <p>
        This permanently deletes <strong>{fullName(row)}</strong>.{terrain
          ? ' The terrain will remain.'
          : ''}
      </p>
      <p class="muted">
        {clock().dateTime(row.modified_at)}{#if row.size_bytes !== null}
          · {bytes(row.size_bytes)}{/if}
      </p>
    {/if}
    {#if !allowed}
      <p class="notice warning" role="alert">
        {action === 'select' && selectionBlock
          ? selectionBlock
          : (row.disabled[action] ?? 'This action is no longer available.')}
      </p>
    {/if}
    <div class="action-group">
      <button disabled={writing} onclick={close}>Cancel</button>
      <button
        class:danger={action === 'delete'}
        class:primary={action === 'select'}
        disabled={blocked || !allowed}
        onclick={() => change(action, row)}
      >
        {action === 'select' ? 'Use on next start' : 'Delete permanently'}
      </button>
    </div>
  {:else}
    <div class="identity">
      <span
        ><Icon name={type.icon} />{row.kind === 'terrain'
          ? type.label
          : (row.world ?? type.label)}</span
      >
      <h3>{row.kind === 'terrain' ? row.world : displayName(row)}</h3>
    </div>
    <div class="facts">
      <div>Modified<strong>{clock().dateTime(row.modified_at)}</strong></div>
      {#if size !== null}
        <div>
          {terrain ? 'Total before compression' : 'Size'}<strong aria-live="polite"
            >{bytes(size)}</strong
          >
        </div>
      {/if}
    </div>
    {#each reasons as reason}
      {#if reason}<p class="notice warning">{reason}</p>{/if}
    {/each}
    {#if catalogue.running && row.actions.includes('download')}
      <p class="notice">Files can change during a live download.</p>
    {/if}
    {#if terrain}
      <p>Save data <strong>{bytes(row.size_bytes)}</strong></p>
      <label class="latch">
        <input type="checkbox" bind:checked={portable} />
        Include terrain
        <span class="muted">{terrain.world} · {bytes(terrain.size_bytes)}</span>
        <ToggleRail checked={portable} />
      </label>
    {/if}
    {#if offered(row, 'download')}
      <div class="action-group transfer">
        {#if !blocked && row.actions.includes('download')}
          <a href={downloadUrl(path, row, portable)} download
            ><Icon name="download" />{terrain ? 'Download ZIP' : 'Download'}</a
          >
        {:else}
          <button disabled><Icon name="download" />Download</button>
        {/if}
      </div>
    {/if}
    {#if !downloadOnly && (row.configured || offered(row, 'select') || offered(row, 'delete'))}
      <div class="action-group">
        {#if row.configured}
          <span class="current"><Icon name="marker" />Next start</span>
        {:else if offered(row, 'select')}
          <button disabled={blocked || !canSelect} onclick={() => (confirm = 'select')}
            ><Icon name="marker" />Use on next start</button
          >
        {/if}
        {#if offered(row, 'delete')}
          <button
            class="danger"
            disabled={blocked || !row.actions.includes('delete')}
            onclick={() => (confirm = 'delete')}><Icon name="trash" />Delete</button
          >
        {/if}
      </div>
    {/if}
  {/if}
  {@render feedback()}
</Dialog>

<style>
  .identity,
  .facts,
  p,
  .current {
    margin: 0;
    padding: 12px var(--panel-padding);
    font-size: 0.8125rem;
    overflow-wrap: anywhere;
  }
  .identity {
    background: linear-gradient(105deg, var(--mod-accent-faint), transparent);
  }
  .identity span,
  .current {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--save-tint);
  }
  h3 {
    margin: 4px 0 0;
    font-size: 1.2rem;
  }
  .facts,
  .action-group,
  p,
  label {
    border: 0;
    border-top: 1px solid var(--mod-border);
  }
  .facts {
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .facts div {
    flex: auto;
  }
  .facts strong {
    display: block;
    color: var(--mod-text);
  }
  .transfer {
    background: var(--mod-accent-surface);
    font-weight: 700;
    color: var(--mod-accent-text-strong);
  }
  .current {
    color: var(--save-current);
    flex: auto;
  }
</style>
