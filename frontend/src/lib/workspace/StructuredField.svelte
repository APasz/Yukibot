<script lang="ts">
  import type { Dependency, Setting, StructuredSetting, EditValues } from './settings';
  import SettingRow from './SettingRow.svelte';
  import Icon from '../Icon.svelte';
  import DeferredPanel from './DeferredPanel.svelte';
  import type { InstancePath } from './api';
  import { accessSummary, whitelistWarning } from './player-access';

  let {
    item,
    path,
    online,
    draft,
    open,
    review,
    toggle,
    settings,
    edits,
    error,
    invalidPath,
    dependency,
    update,
  }: {
    item: StructuredSetting;
    path: InstancePath;
    online: readonly string[];
    draft?: StructuredSetting;
    open: boolean;
    review?: (element: HTMLElement) => void;
    toggle: () => void;
    settings: ReadonlyMap<string, Setting>;
    edits: EditValues;
    error?: string;
    invalidPath?: readonly (string | number)[];
    dependency?: Dependency;
    update: (field: StructuredSetting) => void;
  } = $props();

  const field = $derived(draft ?? item);
  const id = $props.id();
  const accessWarning = $derived(field.renderer === 'player-access' && whitelistWarning(field));
  const action = $derived(
    item.renderer === 'player-access'
      ? 'players'
      : item.renderer === 'spawn-pools'
        ? 'pools'
        : item.shape.item_label
          ? item.shape.item_label.toLowerCase() + 's'
          : item.label,
  );

  function summary(data: StructuredSetting): string {
    if (data.unavailable) return 'Unavailable';
    if (data.renderer === 'player-access') return accessSummary(data);
    if (data.renderer === 'spawn-pools')
      return data.value.length
        ? data.value.length + ' / ' + data.pools.length + ' overridden'
        : 'Inherit family values';
    if (!data.present) return 'Unset';
    if (Array.isArray(data.value)) {
      const noun = data.shape.item_label?.toLowerCase() ?? 'item';
      return data.value.length + ' ' + noun + (data.value.length === 1 ? '' : 's');
    }
    if (data.value && typeof data.value === 'object')
      return Object.keys(data.value).length + ' fields';
    return String(data.value);
  }
</script>

<SettingRow
  {item}
  {error}
  {dependency}
  saved={item.renderer === 'player-access' && !item.unavailable
    ? item.players.length + (item.players.length === 1 ? ' player' : ' players')
    : summary(item)}
  changed={!!draft}
  undo={() => update(item)}
>
  <div class="summary" class:players={field.renderer === 'player-access'}>
    {#if accessWarning}
      <span class="warning" role="status">{accessWarning}</span>
    {:else}
      <span class="muted">{summary(field)}</span>
    {/if}
    <button
      type="button"
      aria-expanded={open}
      aria-controls={open ? id : undefined}
      onclick={toggle}
    >
      {open
        ? 'Close'
        : !field.can_edit || field.unavailable
          ? 'View'
          : field.renderer === 'player-access'
            ? 'Manage'
            : 'Edit'}
      {action}
      <Icon name={open ? 'chevron-down' : 'arrow-right'} />
    </button>
  </div>
  {#if field.renderer === 'generic' && !field.unavailable && field.empty_warning && Array.isArray(field.value) && !field.value.length}
    <span class="warning" role="status">{field.empty_warning}</span>
  {/if}
  {#snippet details()}
    {#if field.renderer === 'spawn-pools'}<span>Inherit follows the family slider or stock.</span
      >{/if}
  {/snippet}
  {#snippet editor()}
    {#if open}
      <div class="nested" {id}>
        {#if field.unavailable}<p role="status">{field.unavailable}</p>{/if}
        {#if field.renderer === 'player-access'}
          {@const current = field}
          {#if !current.unavailable}
            <DeferredPanel
              active
              label={current.label}
              load={() => import('./PlayerAccess.svelte')}
            >
              {#snippet children(PlayerAccess)}
                <fieldset aria-label="Player Access" {@attach review}>
                  <PlayerAccess field={current} reviewing={!!review} {path} {online} {update} />
                </fieldset>
              {/snippet}
            </DeferredPanel>
          {/if}
        {:else if field.renderer === 'spawn-pools'}
          {@const current = field}
          <DeferredPanel active label={current.label} load={() => import('./SpawnPools.svelte')}>
            {#snippet children(SpawnPools)}
              <fieldset disabled={!!dependency} {@attach review}>
                <SpawnPools
                  field={current}
                  reviewing={!!review}
                  {invalidPath}
                  {settings}
                  {edits}
                  update={(value) => update({ ...current, value })}
                />
              </fieldset>
            {/snippet}
          </DeferredPanel>
        {:else if field.unavailable || (!field.can_edit && !field.shape.item_label)}
          <pre {@attach review}>{field.present
              ? JSON.stringify(field.value, null, 2)
              : 'Unset'}</pre>
        {:else}
          {@const current = field}
          <DeferredPanel
            active
            label={current.label}
            load={() => import('./StructuredInput.svelte')}
          >
            {#snippet children(StructuredInput)}
              <fieldset
                disabled={!current.can_edit || !!dependency}
                aria-label={current.label + ' editor'}
                {@attach review}
              >
                <StructuredInput
                  label={current.label}
                  {invalidPath}
                  shape={current.shape}
                  value={current.present ? current.value : undefined}
                  update={(value) =>
                    update({ ...current, value: value ?? null, present: value !== undefined })}
                />
              </fieldset>
            {/snippet}
          </DeferredPanel>
        {/if}
      </div>
    {/if}
  {/snippet}
</SettingRow>

<style>
  .nested {
    container-type: inline-size;
    background: var(--mod-card-2);
    border: 1px solid var(--mod-border-hot);
    border-left: 3px solid var(--mod-accent);
    margin: 4px var(--row-pad) 12px var(--indent);
    min-width: 0;
  }
  fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    min-width: 0;
  }
  .summary {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
    font-size: 0.8rem;
  }
  .players > span {
    line-height: 1.35;
  }
  .players button {
    flex-shrink: 0;
    max-width: max(6rem, 100% - 11.5rem);
    padding-block: 0;
    line-height: 1.25;
  }
  button {
    white-space: normal;
    padding-inline: 8px;
  }
  button[aria-expanded='true'],
  .warning {
    color: var(--mod-accent-text);
  }
  .warning {
    font-size: 0.8rem;
  }
  p,
  pre {
    padding: 8px 12px;
    white-space: pre-wrap;
    color: var(--mod-negative-text);
  }
</style>
