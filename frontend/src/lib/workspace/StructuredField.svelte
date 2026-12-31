<script lang="ts">
  import type { Snippet } from 'svelte';
  import { ruleCount } from './spawn-pools';
  import type { Dependency, StructuredSetting } from './settings';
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
    reload,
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
    reload: Snippet;
    error?: string;
    invalidPath?: readonly (string | number)[];
    dependency?: Dependency;
    update: (field: StructuredSetting) => void;
  } = $props();

  const field = $derived(draft ?? item);

  const accessWarning = $derived(field.renderer === 'player-access' && whitelistWarning(field));
  const action = $derived(
    item.renderer === 'player-access'
      ? 'players'
      : item.renderer === 'spawn-pools'
        ? 'spawn rules'
        : item.shape.item_label
          ? item.shape.item_label.toLowerCase() + 's'
          : item.label,
  );

  function summary(data: StructuredSetting): string {
    if (data.unavailable) return 'Unavailable';
    if (data.renderer === 'player-access') return accessSummary(data);
    if (data.renderer === 'spawn-pools') {
      const count = ruleCount(data.value);
      return count ? count + (count === 1 ? ' rule' : ' rules') : 'Stock weights';
    }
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

{#snippet status()}
  {#if accessWarning}
    <span class="warning" role="status">{accessWarning}</span>
  {:else}
    <span class="muted">{summary(field)}</span>
  {/if}
{/snippet}
{#snippet emptyWarning()}
  {#if field.renderer === 'generic' && !field.unavailable && field.empty_warning && Array.isArray(field.value) && !field.value.length}
    <span class="warning" role="status">{field.empty_warning}</span>
  {/if}
{/snippet}

{#if !open}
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
      {#if draft || field.renderer === 'player-access'}{@render status()}{:else}<span></span>{/if}
      <button type="button" data-open onclick={toggle}>
        {!field.can_edit || field.unavailable
          ? 'View'
          : field.renderer === 'player-access'
            ? 'Manage'
            : 'Edit'}
        {action}<Icon name="arrow-right" />
      </button>
    </div>
    {@render emptyWarning()}
  </SettingRow>
{:else}
  <section
    class="focus validated-fields"
    class:spawn={field.renderer === 'spawn-pools' && !field.unavailable}
    data-setting={item.key}
  >
    <div class="focus-head">
      <button type="button" data-back aria-label="All settings" onclick={toggle}
        ><Icon name="arrow-left" />All settings</button
      >
      <h3>{item.label}</h3>
      <div data-draft class:access={field.renderer === 'player-access'}>{@render status()}</div>
      {#if draft}
        <button
          type="button"
          aria-label={'Undo ' + item.label}
          data-tooltip="Undo edit"
          onclick={() => update(item)}><Icon name="undo" /></button
        >
      {/if}
      {@render reload()}
    </div>
    {@render emptyWarning()}
    {#if dependency}<div class="notice">
        {dependency.reason}<button onclick={dependency.show}>{dependency.label}</button>
      </div>{/if}
    {#if error}<div class="issue" role="alert">{error}</div>{/if}
    <div class="nested">
      {#if field.unavailable}<p role="status">{field.unavailable}</p>{/if}
      {#if field.unavailable && field.renderer !== 'generic'}
        {#if field.renderer === 'spawn-pools' && ruleCount(field.value)}
          <pre {@attach review}>{JSON.stringify(field.value, null, 2)}</pre>
        {/if}
      {:else if field.renderer === 'player-access'}
        {@const current = field}
        <DeferredPanel active label={current.label} load={() => import('./PlayerAccess.svelte')}>
          {#snippet children(PlayerAccess)}
            <fieldset aria-label="Player Access" {@attach review}>
              <PlayerAccess field={current} reviewing={!!review} {path} {online} {update} />
            </fieldset>
          {/snippet}
        </DeferredPanel>
      {:else if field.renderer === 'spawn-pools'}
        {@const saved = item.renderer === 'spawn-pools' ? item.value : field.value}
        {@const current = field}
        <DeferredPanel active label={current.label} load={() => import('./SpawnPools.svelte')}>
          {#snippet children(SpawnPools)}
            <fieldset aria-label={current.label} disabled={!!dependency} {@attach review}>
              <SpawnPools
                {saved}
                field={current}
                reviewing={!!review}
                {invalidPath}
                update={(value) => update({ ...current, value })}
              />
            </fieldset>
          {/snippet}
        </DeferredPanel>
      {:else if field.unavailable || (!field.can_edit && !field.shape.item_label)}
        <pre {@attach review}>{field.present ? JSON.stringify(field.value, null, 2) : 'Unset'}</pre>
      {:else}
        {@const current = field}
        <DeferredPanel active label={current.label} load={() => import('./StructuredInput.svelte')}>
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
  </section>
{/if}

<style>
  .focus {
    min-width: 0;
    background: var(--mod-card);
    border-top: 1px solid var(--mod-border);
    --focus-outline-offset: -2px;
  }
  .spawn {
    display: flex;
    flex-direction: column;
    min-height: calc(
      100dvh - var(--panel-scroll-margin) - var(--save-bar-height) - 2 * var(--layout-gap) - 12px
    );
  }
  .spawn .nested {
    flex: 1;
    container-type: size;
    min-height: 390px;
  }
  .spawn fieldset {
    display: flex;
    flex-direction: column;
    height: 100%;
  }
  .focus-head {
    position: sticky;
    top: var(--below-tabs);
    z-index: 3;
    display: flex;
    align-items: stretch;
    flex-wrap: wrap;
    background: var(--mod-card-2);
    border-bottom: 1px solid var(--mod-border-hot);
  }
  .focus-head :global(button) {
    border: 0;
    border-inline-start: 1px solid var(--mod-border);
    min-height: 44px;
  }
  .focus-head button[data-back] {
    color: var(--mod-accent-text);
    border-width: 0 1px 0 0;
  }
  h3,
  [data-draft] {
    display: flex;
    align-items: center;
    padding: 4px 12px;
    margin: 0;
  }
  h3 {
    flex: 1;
    font-size: 0.94rem;
    overflow-wrap: anywhere;
  }
  [data-draft] {
    font-size: 0.78rem;
  }
  .nested {
    --sidebar-width: clamp(180px, 21%, 264px);
    container: subview / inline-size;
    min-width: 0;
  }
  .issue,
  .focus > .warning {
    display: block;
    padding: 6px 12px;
    background: var(--mod-card-2);
  }
  .issue {
    color: var(--mod-negative-text);
    font-size: 0.82rem;
  }
  .focus:has(:global(.field-error)) .issue {
    display: none;
  }
  @container settings (width < 760px) {
    [data-draft] {
      order: 1;
      flex-basis: 100%;
      border-top: 1px solid var(--mod-border);
    }
    .focus-head :global(button span) {
      display: none;
    }
  }
  @container settings (width < 450px) {
    .access {
      min-height: calc(2lh + 11px);
    }
    .focus-head button[data-back] {
      font-size: 0;
      gap: 0;
    }
    h3 {
      padding-inline: 6px;
      font-size: 0.84rem;
    }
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
  .warning {
    color: var(--mod-accent-text);
    font-size: 0.8rem;
  }
  p,
  pre {
    padding: 8px 12px;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    color: var(--mod-negative-text);
  }
</style>
