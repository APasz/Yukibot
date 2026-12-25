<script lang="ts">
  import Icon from '../../Icon.svelte';
  import Dialog from '../../Dialog.svelte';
  import { formatModified } from '../files';
  import Artwork from './Artwork.svelte';
  import FileLine from './FileLine.svelte';
  import { deletion, uploader, type Blueprint, type Part, type Selection } from './catalogue';

  let {
    row,
    blocked,
    remove,
  }: {
    row: Blueprint;
    blocked: boolean;
    remove: (selection: Selection) => void;
  } = $props();

  const config = $derived(row.config_file);
  const separateOwners = $derived(
    config && (row.delete_requires_sudo || uploader(row) !== uploader(config)),
  );
  // Keep the exact files the user agreed to delete, even if the catalogue refreshes.
  let pending = $state.raw<{ row: Blueprint; part: Part }>();
  const confirmation = $derived(pending?.row === row ? deletion(row, pending.part) : undefined);
</script>

<div class="heading" style:--colour={row.icon?.colour ?? 'var(--mod-accent)'}>
  <Artwork icon={row.icon} detail />
  <div>
    <small>Shared blueprint</small>
    <h3>{row.title}</h3>
    <time datetime={row.modified_at}>{formatModified(row.modified)}</time>
  </div>
</div>
<FileLine
  label={row.label}
  size={row.size_bytes}
  part="module"
  owner={separateOwners ? uploader(row) : undefined}
  conflict={row.ownership_conflict}
/>
{#if config}
  <FileLine
    label={config.label}
    size={config.size_bytes}
    part="config"
    owner={separateOwners ? uploader(config) : undefined}
    conflict={config.ownership_conflict}
  />
{:else}
  <div class="missing"><Icon name="info" />This module has no config.</div>
{/if}
{#if !separateOwners}
  <div class="owner" class:conflict={row.ownership_conflict}>
    <Icon name={row.ownership_conflict ? 'alert' : 'badge'} />{uploader(row)}
  </div>
{/if}
{#if config?.can_delete}
  <button class="remove" disabled={blocked} onclick={() => (pending = { row, part: 'config' })}
    ><Icon name="trash" />Delete config only</button
  >
{/if}
{#if row.can_delete}
  <button
    class="remove danger"
    disabled={blocked}
    onclick={() => (pending = { row, part: 'module' })}
    ><Icon name="trash" />{deletion(row, 'module').label}</button
  >
{/if}

{#if confirmation}
  {@const action = confirmation}
  <Dialog title={action.title} flush onclose={() => (pending = undefined)}>
    <p>
      {#if pending?.part === 'config'}The module will stay in the shared library.{:else}This removes <strong
          >{row.title}</strong
        > from every linked session.{/if}
    </p>
    {#each action.files as file (file.id)}
      <FileLine
        label={file.label}
        size={file.size_bytes}
        part={file === row ? 'module' : 'config'}
      />
    {/each}
    <p class="warn"><Icon name="alert" />Deletion cannot be undone.</p>
    {#snippet footer()}
      <div class="action-group">
        <button onclick={() => (pending = undefined)}>Cancel</button>
        <button
          class="stop"
          disabled={blocked || !action.target.can_delete}
          onclick={() => {
            remove({ id: action.target.id, revision: row.revision });
            pending = undefined;
          }}><Icon name="trash" />{action.label}</button
        >
      </div>
    {/snippet}
  </Dialog>
{/if}

<style>
  .heading,
  .owner,
  .missing,
  .warn {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .heading {
    gap: 14px;
    padding: 20px 16px;
    background:
      var(--blueprint-grid),
      linear-gradient(
        115deg,
        color-mix(in srgb, var(--colour) 25%, var(--mod-card)),
        var(--mod-card-2)
      );
    background-size:
      16px 16px,
      16px 16px,
      auto;
    border-bottom: 1px solid var(--mod-border);
  }
  .heading div {
    min-width: 0;
  }
  small {
    text-transform: uppercase;
    letter-spacing: 0.1em;
    color: var(--mod-accent-text);
    font-size: 11px;
    font-weight: 750;
  }
  h3 {
    font-size: 20px;
    letter-spacing: -0.025em;
    margin: 4px 0;
    line-height: 1.25;
    overflow-wrap: anywhere;
  }
  time,
  .owner,
  .missing {
    font-size: 12px;
    color: var(--mod-muted);
  }
  .owner,
  .missing {
    padding: 12px 16px;
  }
  .owner {
    background: var(--mod-card-2);
    min-height: 50px;
    overflow-wrap: anywhere;
  }
  .conflict,
  .warn {
    color: var(--mod-warning);
  }
  .remove {
    min-height: 44px;
    width: 100%;
    border-width: 0;
    background: var(--mod-card);
  }
  .owner + .remove,
  .remove + .remove {
    border-top: 1px solid var(--mod-border);
  }
  .danger {
    background: color-mix(in srgb, var(--mod-negative) 6%, var(--mod-card));
  }
  p {
    padding: 14px 16px;
    margin: 0;
    font-size: 14px;
  }
  .action-group {
    border-width: 1px 0 0;
  }
</style>
