<script lang="ts">
  import ColorPicker from '../lib/ColorPicker.svelte';
  import Icon from '../lib/Icon.svelte';
  import limits from '../generated/map-limits.json';
  import type { MapController } from './client.svelte';
  import type { Annotation } from './types';
  import { defaultColor } from './overlays';

  let { client, unavailable }: { client: MapController; unavailable: boolean } = $props();
  let labelInput = $state<HTMLInputElement>();
  let deleting = $state.raw<Annotation>();
  const selected = $derived(client.selected);
  const draft = $derived(client.draft);
  const point = $derived(draft?.shape === 'marker');
  const blocked = $derived(client.busy || unavailable);

  $effect(() => {
    if (draft?.phase === 'labeling') labelInput?.focus({ preventScroll: true });
  });
</script>

{#if draft}
  {#if client.conflict}
    <p role="alert">
      This annotation changed while you were editing. Your draft is intact.{client.canCreate
        ? ' Save a new copy or discard to see the latest version.'
        : ''}
    </p>
  {:else if !client.canModifyDraft}
    <p role="alert">Editing access changed. Your draft is still here.</p>
  {/if}
  <form
    onsubmit={(event) => {
      event.preventDefault();
      if (!blocked) void client.saveDraft();
    }}
  >
    {#if draft.phase !== 'labeling'}
      <strong class="hint" aria-live="polite">
        {#if point}
          {draft.points.length ? 'Choose a new position' : 'Choose a position'}
        {:else if draft.points.length === limits.maxAnnotationPoints}
          Point limit reached
        {:else}
          {draft.points.length}
          {draft.points.length === 1 ? 'point' : 'points'}
          {#if draft.phase === 'reshaping'}
            · Drag to move or tap to extend{:else if !draft.points.length}
            · Tap to start a line{/if}
        {/if}
      </strong>
    {:else}
      <label class="field-cell">
        <span class="field-label">{point ? 'Point' : 'Line'} label</span>
        <input
          bind:this={labelInput}
          bind:value={draft.label}
          maxlength={limits.maxAnnotationLabel}
          disabled={client.busy}
          required
          autocomplete="off"
        />
      </label>
    {/if}
    <div class="color">
      <ColorPicker
        id="map-color"
        label="Annotation colour"
        embedded
        value={draft.color_hex}
        disabled={client.busy}
        isDefault={draft.color_hex === defaultColor}
        onchange={(hex) => client.setColor(hex)}
        onreset={() => client.setColor(defaultColor)}
      />
    </div>
    {#if draft.phase !== 'labeling' && !point}
      <label class="selection-row">
        <input
          type="checkbox"
          checked={client.prefs.data.snap}
          onchange={(event) => client.prefs.update({ snap: event.currentTarget.checked })}
        />
        45° snap
      </label>
    {/if}
    <div class="action-group">
      {#if draft.phase !== 'labeling'}
        {#if !point}
          <button type="button" disabled={!draft.points.length} onclick={() => client.undo()}
            ><Icon name="undo" />Undo point</button
          >
        {/if}
        <button type="button" onclick={() => client.cancelDraft()}>Cancel</button>
        {#if !point || draft.points.length}
          <button
            type="button"
            class="primary"
            disabled={!client.canFinish}
            onclick={() => client.changePhase('labeling')}><Icon name="check" />Finish</button
          >
        {/if}
      {:else}
        <button
          type="button"
          disabled={client.busy}
          onclick={() => client.changePhase(point ? 'drawing' : 'reshaping')}
          ><Icon name={point ? 'location' : 'route'} />{point ? 'Move' : 'Reshape'}</button
        >
        <button type="button" disabled={client.busy} onclick={() => client.cancelDraft()}
          >Discard</button
        >
        {#if client.conflict}
          <button
            class="primary"
            type="button"
            disabled={blocked || !client.canSave}
            onclick={(event) => {
              if (event.currentTarget.form?.reportValidity()) void client.saveDraft('copy');
            }}><Icon name="save" />{client.busy ? 'Saving…' : 'Save as new'}</button
          >
        {:else}
          <button class="primary" type="submit" disabled={blocked || !client.canSave}
            ><Icon name="save" />{client.busy ? 'Saving…' : 'Save'}</button
          >
        {/if}
      {/if}
    </div>
  </form>
{:else if selected}
  <div class="details">
    <div class="summary" style:--color={selected.color_hex}>
      <Icon name={selected.shape === 'marker' ? 'location' : 'route'} />
      <strong>{selected.label}</strong>
      {#if selected.created_by_name}<span>By {selected.created_by_name}</span>{/if}
    </div>
    <div class="action-group">
      {#if selected.can_modify}
        {#if deleting === selected}
          <button disabled={client.busy} onclick={() => (deleting = undefined)}>Cancel</button>
          <button
            class="stop"
            disabled={blocked}
            onclick={() => {
              if (deleting === selected) void client.deleteSelected();
              deleting = undefined;
            }}><Icon name="trash" />Confirm delete</button
          >
        {:else}
          <button class="danger" disabled={blocked} onclick={() => (deleting = selected)}
            ><Icon name="trash" />Delete</button
          >
          <button disabled={blocked} onclick={() => client.edit()}
            ><Icon name="pencil" />Edit</button
          >
        {/if}
      {/if}
      {#if deleting !== selected || !selected.can_modify}
        <button class="primary" disabled={client.busy} onclick={() => client.select()}
          ><Icon name="check" />Done</button
        >
      {/if}
    </div>
  </div>
{/if}

<style>
  form,
  .details {
    display: flex;
    align-items: stretch;
    flex-wrap: wrap;
    gap: 1px;
    border-top: 1px solid var(--mod-border);
    background: var(--mod-border);
  }
  .summary,
  .hint,
  .field-cell {
    flex: 1 1 12rem;
    min-width: 0;
  }
  .summary,
  .hint,
  .color,
  .action-group,
  .selection-row {
    background: var(--mod-card);
  }
  .summary,
  .hint,
  .color {
    display: flex;
    align-items: center;
  }
  .summary,
  .hint {
    gap: 9px;
    padding: 8px 12px;
    font-size: 0.8rem;
  }
  .summary :global(svg) {
    color: var(--color);
    flex: none;
  }
  .summary strong,
  .summary span {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }
  .summary span {
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .hint::before {
    content: '';
    width: 6px;
    height: 6px;
    background: var(--mod-accent);
  }
  .color {
    flex: 1 1 10rem;
    max-width: 14rem;
    min-width: 0;
  }
  .color :global(.color-control) {
    width: 100%;
  }
  .action-group {
    border: 0;
    flex: 1 1 auto;
  }
  .selection-row {
    flex: 1 0 auto;
    justify-content: center;
  }
  .selection-row:has(input:checked) {
    background: var(--mod-accent-panel);
  }
  p {
    margin: 0;
    padding: 8px 12px;
    font-size: 0.8rem;
    background: var(--mod-warning-surface);
    color: var(--mod-warning-text);
  }
  @container (width < 560px) {
    .hint,
    .field-cell,
    .summary {
      flex-basis: 100%;
    }
    .action-group {
      flex-basis: 100%;
    }
    .color {
      max-width: none;
    }
    .action-group button {
      padding-inline: 6px;
    }
  }
</style>
