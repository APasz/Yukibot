<script lang="ts">
  import { hintLabels, type Setting, type StructuredSetting, type EditValues } from './settings';
  import SpawnPools from './SpawnPools.svelte';
  import StructuredInput from './StructuredInput.svelte';

  let {
    item,
    draft,
    settings,
    edits,
    error,
    invalidPath,
    reason,
    update,
  }: {
    item: StructuredSetting;
    draft?: StructuredSetting;
    settings: ReadonlyMap<string, Setting>;
    edits: EditValues;
    error?: string;
    invalidPath?: readonly (string | number)[];
    reason?: string;
    update: (field: StructuredSetting) => void;
  } = $props();

  const field = $derived(draft ?? item);
  let open = $state(false);
</script>

<details
  data-editor={field.shape.editor}
  data-invalid={error ? '' : undefined}
  bind:open
  class:changed={!!draft}
>
  <summary>
    <strong>{field.label}</strong>
    {#if field.renderer === 'spawn-pools'}
      <span class="muted">{field.value.length} / {field.pools.length} overridden</span>
    {:else if Array.isArray(field.value) && field.shape.item_label && !field.unavailable}
      <span class="muted">{field.value.length}</span>
    {/if}
    {#if !field.can_edit}<span>Read only</span>{/if}
    {#if draft}<span>Edited</span>{/if}
    {#if reason}<span class="muted">{reason}</span>{/if}
    {#if error}<span role="alert">{error}</span>{/if}
    {#if field.renderer === 'generic' && !field.unavailable && field.empty_warning && Array.isArray(field.value) && !field.value.length}
      <span class="warning" role="status">{field.empty_warning}</span>
    {/if}
  </summary>
  {#if open}
    <div class="info">
      <div>
        {field.description}
        <div class="muted">
          Requires {field.permission_level}
          {#each hintLabels(field.shape) as hint}
            · {hint}{/each}
          {#if field.renderer === 'spawn-pools'}
            · Inherit follows the family slider or stock.{/if}
        </div>
      </div>
      {#if draft}<button onclick={() => update(item)}>Undo</button>{/if}
    </div>
    {#if field.unavailable}<p role="status">{field.unavailable}</p>{/if}
    {#if field.renderer === 'spawn-pools'}
      {@const current = field}
      <fieldset disabled={!!reason}>
        <SpawnPools
          field={current}
          {invalidPath}
          {settings}
          {edits}
          update={(value) => update({ ...current, value })}
        />
      </fieldset>
    {:else if field.unavailable || (!field.can_edit && !field.shape.item_label)}
      <pre>{field.present ? JSON.stringify(field.value, null, 2) : 'Unset'}</pre>
    {:else}
      {@const current = field}
      <fieldset disabled={!current.can_edit || !!reason} aria-label={current.label}>
        <StructuredInput
          label={current.label}
          {invalidPath}
          shape={current.shape}
          value={current.present ? current.value : undefined}
          update={(value) =>
            update({ ...current, value: value ?? null, present: value !== undefined })}
        />
      </fieldset>
    {/if}
  {/if}
</details>

<style>
  details {
    container-type: inline-size;
    border-top: 1px solid var(--mod-border);
    min-width: 0;
    overflow-wrap: anywhere;
  }
  fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    min-width: 0;
  }
  .warning {
    font-size: 0.84rem;
    color: var(--mod-accent-text);
  }
  summary,
  .info,
  p,
  pre {
    padding: 10px 14px;
  }
  summary {
    cursor: pointer;
    font-size: 0.88rem;
  }
  span {
    margin-left: 8px;
    font-size: 0.8rem;
  }
  .info {
    display: flex;
    align-items: center;
    gap: 12px;
    justify-content: space-between;
    font-size: 0.8rem;
  }
  .info .muted {
    margin-top: 4px;
  }
  .changed summary {
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
  }
  [role='alert'],
  p {
    color: var(--mod-negative-text);
  }
  @container (max-width: 480px) {
    .info {
      flex-wrap: wrap;
      gap: 6px;
    }
  }
  pre {
    white-space: pre-wrap;
  }
</style>
