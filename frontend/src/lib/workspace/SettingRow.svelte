<script lang="ts">
  import type { Snippet } from 'svelte';
  import Icon, { type IconName } from '../Icon.svelte';
  import TooltipControl from '../TooltipControl.svelte';
  import {
    hintLabels,
    settingGroup,
    settingSource,
    timingLabels,
    type Dependency,
    type Field,
  } from './settings';

  let {
    item,
    saved,
    changed,
    dependency,
    error,
    undo,
    reset,
    children,
    details,
    editor,
  }: {
    item: Field;
    saved: string | Snippet;
    changed: boolean;
    dependency?: Dependency;
    error?: string;
    undo: () => void;
    reset?: { label: string; disabled: boolean; apply: () => void };
    children: Snippet;
    details?: Snippet;
    editor?: Snippet;
  } = $props();

  const id = $props.id();
  let expanded = $state(false);
  const hints = $derived('shape' in item ? item.shape : item.hints);
  const extra = $derived('extra' in item ? item.extra : undefined);
  const description = $derived(item.description || extra?.description);
  const pending = $derived('has_pending_value' in item && item.has_pending_value);
</script>

{#snippet fact(tooltip: string, value: string, icon?: IconName, accent = false)}
  <TooltipControl class={accent ? 'fact source' : 'fact'} {tooltip} label={value}>
    {#if icon}
      <Icon name={icon} /><span>{value}</span>
    {:else}
      <code>{value}</code>
    {/if}
  </TooltipControl>
{/snippet}

<section
  data-setting={item.key}
  class="setting validated-fields"
  class:compact={!expanded && !editor && !dependency}
  class:changed
  data-editor={hints.editor}
  data-invalid={error ? '' : undefined}
>
  <div class="line" class:masked={typeof saved !== 'string'}>
    <button
      type="button"
      class="entry"
      aria-expanded={expanded}
      aria-controls={expanded ? id : undefined}
      aria-describedby={typeof saved === 'string' ? id + '-saved' : undefined}
      aria-label={item.label + ' details'}
      onclick={() => (expanded = !expanded)}
    >
      <span class="name"><Icon name="chevron-down" />{item.label}</span>
      {#if typeof saved === 'string'}
        <span id={id + '-saved'} class="saved">
          <span data-tooltip={saved}>{saved}</span>
          {#if pending}<small>Pending</small>{/if}
        </span>
      {/if}
    </button>
    {#if typeof saved !== 'string'}
      <div class="saved">
        {@render saved()}
        {#if pending}<small>Pending</small>{/if}
      </div>
    {/if}
    <div data-draft class="control">{@render children()}</div>
    {#if changed}
      <button
        class="undo"
        type="button"
        aria-label={'Undo ' + item.label}
        data-tooltip="Undo edit"
        onclick={undo}><Icon name="undo" /></button
      >
    {:else if !item.can_edit}
      <span class="locked" data-tooltip="Read only" aria-label="Read only"
        ><Icon name="disabled" /></span
      >
    {/if}
    {#if dependency}
      <div class="note muted">
        {dependency.reason}
        <button type="button" class="jump" onclick={dependency.show}
          >{dependency.label} <Icon name="arrow-right" /></button
        >
      </div>
    {/if}
    {#if error && editor}
      <div class="note" role="alert">{error}</div>
    {/if}
  </div>
  {#if expanded}
    {@const labels = hintLabels(item)}
    <div class="details" {id}>
      {#if reset}
        <button class="reset" type="button" disabled={reset.disabled} onclick={reset.apply}>
          <Icon name="refresh" />Reset to {reset.label}
        </button>
      {/if}
      <div class="copy">
        {#if description}<p>{description}</p>{/if}
        {@render details?.()}
        {#if labels.length}
          <div class="metadata muted">
            {#each labels as hint}<span>{hint}</span>{/each}
          </div>
        {/if}
      </div>
      <div class="facts">
        {@render fact(extra ? 'Keys' : 'Key', extra ? item.key + ' + ' + extra.key : item.key)}
        {@render fact('Group', settingGroup(item), 'folder')}
        {@render fact(
          'Source',
          settingSource(item),
          item.source_label ? 'package' : 'gamepad',
          true,
        )}
        {@render fact('Permission', item.permission_level + ' to edit', 'shield-check')}
        {@render fact(
          'Applies',
          hints.applies ? timingLabels[hints.applies] : 'Unspecified',
          'schedule',
        )}
      </div>
    </div>
  {/if}
  {@render editor?.()}
</section>

<style>
  .setting {
    background: var(--mod-card);
    overflow-wrap: anywhere;
    border-top: 1px solid var(--mod-border);
    min-width: 0;
  }
  @media screen {
    /* Offscreen estimates must never replace content that can wrap or be resized. */
    .compact .control:not(:has(:global(:is(textarea, .latch, small)))) {
      content-visibility: auto;
      contain-intrinsic-block-size: var(--control-height);
    }
  }
  .line {
    --row-control-border: 0px;
    position: relative;
    display: grid;
    grid-template-columns: var(--columns);
    align-items: center;
    column-gap: var(--row-gap);
    padding-inline: var(--row-pad);
  }
  .entry,
  .undo {
    white-space: normal;
    min-width: 0;
    padding: 0;
    background: transparent;
    border: 0;
  }
  .entry {
    display: grid;
    grid-template-columns: subgrid;
    grid-column: 1 / 3;
    gap: inherit;
    text-align: left;
  }
  .masked .entry {
    grid-column: 1;
  }
  .masked > .saved {
    position: relative;
    container: privacy / inline-size;
  }
  /* Stretch the native disclosure button across the gaps, behind the interactive controls. */
  .entry::before {
    content: '';
    position: absolute;
    inset: 0;
  }
  .name {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .name :global(svg) {
    transform: rotate(-90deg);
    color: var(--mod-muted);
  }
  .entry[aria-expanded='true'] :global(svg) {
    transform: none;
    color: inherit;
  }
  .entry[aria-expanded='true'],
  .undo,
  .saved small {
    color: var(--mod-accent-text);
  }
  .saved {
    color: var(--mod-muted);
    font-weight: 500;
    min-width: 0;
  }
  .saved > span {
    overflow: hidden;
    display: -webkit-box;
    line-clamp: 2;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
  }
  .saved small {
    display: block;
  }
  .locked {
    text-align: center;
    color: var(--mod-muted);
  }
  .entry:hover:enabled {
    background: transparent;
  }
  .line:has(.entry:hover),
  .changed .line {
    background: var(--mod-accent-wash);
  }
  .changed .line {
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  [data-invalid] .line {
    box-shadow: inset 3px 0 var(--mod-negative);
  }
  .control,
  .undo {
    position: relative;
    min-width: 0;
  }
  .undo {
    justify-self: center;
    width: var(--control-height);
    --focus-outline-offset: -2px;
  }
  .control {
    display: flex;
    flex-direction: column;
    align-self: stretch;
    --focus-outline-offset: -2px;
  }
  .control > :global(:first-child) {
    flex-grow: 1;
  }
  .control:has(> :global(.value-caption)) {
    flex-direction: row;
  }
  .control > :global(.value-caption) {
    order: -1;
    border-inline-start: 1px solid var(--mod-border-hot);
  }
  .control > :global(.latch) {
    min-height: var(--control-height);
    border: 1px solid var(--mod-border-hot);
  }
  /* Keep the border inside each control's hit area, including grouped inputs. */
  .control > :global(.control-group) {
    border-block: 0;
  }
  .control > :global(.control-group) > :global(:is(input, select, button)) {
    border-block: var(--row-control-border) solid var(--mod-border-hot);
  }
  .control > :global(:is(.latch, .picker, select, textarea)),
  .control > :global(.numeric) > :global(:is(.track, .exact, .picker, select)),
  .control > :global(.summary) > :global(button) {
    border-block-width: var(--row-control-border);
  }
  .jump {
    position: relative;
    border: 0;
    background: transparent;
    padding: 0 6px;
    color: var(--mod-accent-text);
    white-space: normal;
    font-size: inherit;
  }
  .note {
    grid-column: 3/-1;
    font-size: 0.77rem;
  }
  [role='alert'] {
    color: var(--mod-negative-text);
  }
  .setting:has(:global(.field-error)) .note[role='alert'] {
    display: none;
  }
  .setting[data-invalid] .control > :global(.picker) {
    outline: 2px solid var(--mod-negative);
    outline-offset: -2px;
  }
  .details {
    display: grid;
    grid-template-columns: minmax(0, 76fr) minmax(0, 24fr);
    gap: 1px;
    background: var(--mod-border);
    border-top: 1px solid var(--mod-border);
  }
  .copy {
    display: grid;
    align-content: center;
    grid-column: 1/-1;
    min-width: 0;
    gap: 4px;
    padding: 6px 12px 6px var(--indent);
    background: var(--mod-card-2);
    font-size: 0.81rem;
  }
  .copy:not(:has(> :global(*))) {
    display: none;
  }
  .copy p {
    white-space: pre-line;
  }
  .metadata {
    display: flex;
    flex-wrap: wrap;
    gap: 3px 12px;
    font-size: 0.74rem;
  }
  .facts {
    display: grid;
    grid-column: 1/-1;
    grid-template-columns: 30fr 20fr 20fr 14fr 16fr;
    gap: 1px;
  }
  .facts :global(.fact) {
    justify-content: flex-start;
    gap: 6px;
    padding: 6px 10px;
    border: 0;
    font-size: 0.77rem;
    font-weight: 500;
    text-align: left;
    white-space: normal;
    cursor: help;
    outline-offset: -2px;
  }
  .facts :global(.fact:first-child) {
    padding-left: var(--indent);
  }
  .facts :global(.source) {
    color: var(--mod-accent-text);
    font-weight: 700;
  }
  code {
    font-size: 0.73rem;
    user-select: text;
  }
  .reset {
    grid-area: 1/2;
    min-height: 56px;
    min-width: 0;
    white-space: normal;
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
    border-color: transparent;
  }
  .reset:disabled {
    opacity: 1;
    color: var(--mod-muted);
    background: var(--mod-card-2);
    font-weight: 500;
  }
  .reset + .copy {
    grid-column: 1;
  }
  .details:not(:has(.copy > :global(*))) .reset {
    grid-column: 1/-1;
  }
  .reset:enabled:hover {
    background: var(--mod-accent-surface);
  }
  @container settings (width > 640px) {
    .note {
      grid-column: 3;
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      column-gap: 6px;
      border-inline: 1px solid var(--mod-border-hot);
      padding-inline: 0.65rem;
    }
    .jump {
      padding-inline: 0;
    }
    .note[role='alert'] {
      padding-block: 6px;
    }
  }
  @container settings (max-width: 640px) {
    .line.masked {
      grid-template-columns: minmax(0, 1fr) min(46%, 180px) var(--control-height);
      column-gap: 4px;
    }
    .masked .name {
      gap: 4px;
    }
    .line {
      --row-control-border: 1px;
    }
    .undo,
    .locked {
      grid-column: 3;
      grid-row: 1;
    }
    .saved {
      font-size: 0.75rem;
      text-align: right;
    }
    .entry .saved > span::before {
      content: 'Saved ';
    }
    .control,
    .note {
      grid-column: 1/-1;
    }
    .facts {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .facts :global(.fact:first-child),
    .details :is(.reset, .copy) {
      grid-column: 1/-1;
    }
    .reset {
      min-height: 50px;
    }
    .details .copy {
      padding-block: 9px;
    }
  }
</style>
