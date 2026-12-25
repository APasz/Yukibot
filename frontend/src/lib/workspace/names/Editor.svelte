<script lang="ts">
  import Dialog from '../../Dialog.svelte';
  import Icon, { type IconName } from '../../Icon.svelte';
  import { quantity } from '../files';
  import type { Draft } from './draft.svelte';
  import { formatNames, type Group } from './names';
  import Mosaic from './Mosaic.svelte';
  import RawText from './RawText.svelte';

  let {
    draft,
    raw = $bindable(),
    title,
    icon,
    color,
    writable,
    clientFiles,
    blocked,
    busy,
    saving,
    save,
    reload,
  }: {
    draft: Draft;
    raw: boolean;
    title: string;
    icon: IconName;
    color: string;
    writable: boolean;
    clientFiles: boolean;
    blocked: boolean;
    busy: boolean;
    saving: boolean;
    save: (draft: Draft) => void;
    reload: () => void;
  } = $props();

  let review = $state.raw<Group>();
  const canSave = $derived(writable && !blocked && draft.ready);
  const locked = $derived(saving || !writable);
  const feedback = $derived(draft.failure || draft.issues.error);
  const changes = $derived(
    [
      draft.index.added.size && draft.index.added.size + ' added',
      draft.index.removed && draft.index.removed + ' removed',
    ]
      .filter(Boolean)
      .join(' · '),
  );
  const showRaw = $derived(raw || !!draft.syntaxError);

  // A modal stays in the browser's top layer even when its tab is hidden.
  $effect(() => {
    if (busy) review = undefined;
  });
</script>

<section class="editor" aria-label={draft.group.label}>
  <header>
    <div class="heading" style:--color={color}>
      <Icon name={icon} />
      <h2 title={draft.group.source_path}>{title}</h2>
      {#if !draft.syntaxError}
        <small>{quantity(draft.names.length, 'name')} · {draft.index.positions.size} unique</small>
      {/if}
    </div>
    <div class="action-group">
      <button aria-pressed={!showRaw} disabled={!!draft.syntaxError} onclick={() => (raw = false)}>
        <Icon name="grid" />Mosaic
      </button>
      <button aria-pressed={showRaw} aria-label="Raw text" onclick={() => (raw = true)}>
        <Icon name="text" />Raw<span> text</span>
      </button>
      <button title="Refresh names" aria-label="Refresh names" disabled={busy} onclick={reload}>
        <Icon name="refresh" />
      </button>
    </div>
  </header>
  {#if showRaw}
    <RawText {draft} {locked} />
  {:else}
    <Mosaic {draft} {locked} />
  {/if}
  <div class="hint">
    <Icon name="info" />
    <span>
      {#if clientFiles}
        Extract the saved ZIP into your game’s Mods directory with matching mods installed.
        {#if draft.group.restart_required}Restart the game after installation.{/if}
      {:else if draft.group.restart_required}
        Restart the server to apply changes.
      {/if}
      {#if !draft.group.restart_required}New assignments update in about 5 seconds. Existing names
        stay unchanged.{/if}
    </span>
  </div>
  <footer class="save-bar">
    <div class="save-bar-status" class:pending={draft.pending} role="status">
      {#if saving}
        <Icon name="spinner" spin />Saving…
      {:else if draft.conflict}
        <Icon name="alert" />Saved names changed. Review the latest list before saving.
      {:else if !writable}
        <Icon name="lock" />{draft.dirty ? 'Read only · Unsaved draft' : 'Read only'}
      {:else if draft.dirty}
        <i></i> Unsaved changes{!draft.syntaxError && changes ? ' · ' + changes : ''}
      {:else if draft.issues.error}
        <Icon name="alert" />Saved list needs attention
      {:else}
        All changes saved
      {/if}
    </div>
    {#if draft.conflict}
      <div class="save-bar-actions action-group">
        {#if draft.latest && !blocked}
          <button class="primary" onclick={() => (review = draft.latest)}
            ><Icon name="compare" />Review changes</button
          >
        {:else}
          <button disabled={busy} onclick={reload}><Icon name="refresh" />Load latest</button>
        {/if}
      </div>
    {:else if writable || draft.dirty}
      <div class="save-bar-actions action-group">
        <button disabled={saving || !draft.dirty} onclick={() => draft.reset()}
          ><Icon name="undo" />Discard</button
        >
        {#if writable}<button class="primary" disabled={!canSave} onclick={() => save(draft)}
            ><Icon name="save" />Save group</button
          >{/if}
      </div>
    {/if}
    {#if feedback && (!draft.conflict || draft.syntaxError)}
      <div class="save-bar-feedback notice error" role="alert">{feedback}</div>
    {:else if draft.issues.warning || draft.group.warning}
      <div class="save-bar-feedback notice warning" role="status">
        {draft.issues.warning || draft.group.warning}
      </div>
    {/if}
  </footer>
</section>

{#if review && review === draft.latest}
  {@const latest = review}
  <Dialog title={'Review ' + title} onclose={() => (review = undefined)}>
    <div class="comparison">
      <label
        >Latest saved names<textarea readonly value={formatNames(latest.names)}></textarea></label
      >
      <label>Your draft<textarea readonly value={draft.text}></textarea></label>
    </div>
    <p>
      Keep your draft to edit against this saved version. Saving later will replace the entire
      group.
    </p>
    <div class="action-group">
      <button
        disabled={busy}
        onclick={() => {
          draft.reset(latest);
          review = undefined;
        }}>Discard draft</button
      >
      <button
        disabled={blocked || !writable}
        class="primary"
        onclick={() => {
          draft.keep();
          review = undefined;
        }}>Keep draft</button
      >
    </div>
  </Dialog>
{/if}

<style>
  .editor {
    container: editor / inline-size;
    width: 100%;
    min-width: 0;
    align-self: start;
    background: var(--mod-card);
    border: var(--rule);
  }
  header,
  .heading,
  .hint {
    display: flex;
    align-items: center;
    gap: 9px;
  }
  header {
    align-items: stretch;
    flex-wrap: wrap;
    gap: 0;
    background: var(--mod-card-2);
    border-bottom: var(--rule);
    min-height: 48px;
  }
  .heading {
    flex: 1;
    gap: 3px 9px;
    flex-wrap: wrap;
    padding: 8px 12px;
  }
  .heading :global(.icon) {
    color: var(--color);
  }
  h2 {
    margin: 0;
    font-size: 1rem;
    letter-spacing: -0.02em;
  }
  small,
  .hint,
  .save-bar-status,
  .save-bar-feedback {
    font-size: 0.77rem;
    color: var(--mod-muted);
  }
  header .action-group {
    border-width: 0 0 0 1px;
    flex-wrap: nowrap;
  }
  header button[aria-pressed='true'] {
    color: var(--mod-accent-text);
    box-shadow: inset 0 2px var(--mod-accent);
    background: var(--mod-accent-surface);
  }
  header button span {
    margin-left: -0.2em;
  }
  .hint {
    padding: 9px 12px;
    border-top: var(--rule);
    background: var(--mod-card-2);
  }
  .hint :global(.icon) {
    color: var(--mod-accent-text);
  }
  .save-bar {
    position: static;
    border-width: 1px 0 0;
    min-height: 44px;
    box-shadow: none;
  }
  .pending {
    color: var(--mod-warning-text);
  }
  .pending i {
    width: 6px;
    height: 6px;
    flex: none;
    background: var(--mod-warning);
  }
  .comparison {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
    gap: 12px;
  }
  .comparison,
  p {
    font-size: 0.83rem;
  }
  .comparison textarea {
    margin-top: 6px;
    height: clamp(10rem, 30dvh, 22rem);
    font:
      0.8rem/1.7 'Fira Code',
      monospace;
  }
  @container editor (width < 510px) {
    header {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
    }
    header .action-group {
      border-width: 1px 0 0;
    }
    header button[aria-pressed] {
      flex: 1;
    }
    header .action-group button:last-child {
      flex: none;
    }
    .save-bar-actions.action-group {
      flex-basis: 100%;
      border-width: 1px 0 0;
    }
  }
  @container editor (width < 340px) {
    header button span {
      display: none;
    }
  }
</style>
