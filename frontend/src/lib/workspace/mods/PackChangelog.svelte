<script lang="ts">
  import Icon from '../../Icon.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { resource } from '../../resource.svelte';
  import type { PackDraft } from './packDraft.svelte';
  import type { Run } from './requests';

  let {
    draft,
    configurationChanged,
    stale,
    onstale,
    run,
  }: {
    draft: PackDraft;
    configurationChanged: boolean;
    stale: boolean;
    onstale: () => void;
    run: Run;
  } = $props();

  const id = $props.id();
  const canPreview = $derived(!stale && !configurationChanged && !draft.conflict && !draft.tooLong);
  const preview = resource(
    'changelog preview',
    () => draft.automatic && canPreview,
    (signal) => draft.preview(signal, onstale),
  );
  const merged = $derived(
    canPreview && draft.automatic && !preview.failed && !preview.loading ? preview.data : null,
  );
  const release = $derived(draft.automatic ? merged?.changelog : draft.notes);
  const length = $derived(merged ? Array.from(merged.changelog).length : draft.length);
  const ready = $derived(
    canPreview && !!release && length <= draft.limit && merged?.automation !== 'unavailable',
  );

  function save() {
    void run(
      async () => {
        if (await draft.save()) return 'Shared draft saved.';
      },
      { draftOnly: true },
    );
  }
</script>

<div class="notes">
  <div class="heading">
    <label for={id}>Changelog</label>
    <span class:over={draft.tooLong}>{draft.length} / {draft.limit}</span>
  </div>
  <textarea
    {id}
    rows="4"
    bind:value={draft.text}
    aria-invalid={draft.tooLong}
    aria-describedby={`${id}-hint`}
    placeholder="Add release notes…"
  ></textarea>
  <p id={`${id}-hint`} class="muted">
    Saved notes are shared with other admins. Publishing saves your edits first.
  </p>
  {#if draft.tooLong}
    <p class="notice warning" role="alert">
      The draft exceeds the character limit. Shorten it before saving.
    </p>
  {/if}
</div>
{#if draft.conflict}
  <div class="review">
    <p class="notice warning" role="alert">The shared draft changed. Review it before saving.</p>
    <pre>{draft.conflict.changelog || 'The shared draft is empty.'}</pre>
    <div class="action-group">
      <button onclick={() => draft.resolve('shared')}>Load shared draft</button>
      <button onclick={() => draft.resolve('local')}>Keep my edits</button>
    </div>
  </div>
{:else if !stale}
  <label class="selection-row">
    <input type="checkbox" bind:checked={draft.automatic} />
    <SelectionLabel text="Include automatic changes" />
  </label>
  <div class="review">
    {#if configurationChanged}
      <p class="notice warning">Save configuration changes before publishing.</p>
    {:else if !draft.automatic}
      <p class="muted">Only your notes will be published.</p>
    {:else if preview.loading}
      <p class="muted" role="status">Preparing preview…</p>
    {:else if preview.failed || merged?.automation === 'unavailable'}
      <p class="notice warning" role="alert">
        Automatic changes are unavailable. Retry or turn them off to use manual notes.
      </p>
      <button onclick={() => preview.reload()}>Retry preview</button>
    {:else if merged?.automation === 'unchanged'}
      <p class="muted">
        No automatic changes. {release
          ? 'Only your notes will be published.'
          : 'Add notes to publish.'}
      </p>
    {:else if release}
      <div class="heading">
        <strong>Publication preview</strong>
        <span class:over={length > draft.limit}>{length} / {draft.limit}</span>
      </div>
      {#if length > draft.limit}
        <p class="notice warning" role="alert">
          Shorten your notes or turn off automatic changes to stay within the limit.
        </p>
      {/if}
      <pre>{release}</pre>
    {/if}
  </div>
{/if}
<div class="action-group">
  <button disabled={!draft.dirty || draft.tooLong || !!draft.conflict} onclick={save}>
    <Icon name="save" />Save draft
  </button>
  <button
    class="primary"
    disabled={!ready}
    onclick={() => run(() => draft.publish(), { pending: () => !!draft.conflict })}
    >Publish pack</button
  >
</div>

<style>
  .notes,
  .review {
    display: grid;
    gap: 0.45rem;
    padding: 10px 13px;
    min-width: 0;
  }
  .heading {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 0.5rem;
    flex-wrap: wrap;
    font-size: 0.8rem;
  }
  .heading span {
    font-variant-numeric: tabular-nums;
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .heading .over {
    color: var(--mod-warning-text);
  }
  .selection-row {
    padding-inline: 13px;
    border-block: 1px solid var(--mod-border);
  }
  .action-group {
    border: 0;
    border-top: 1px solid var(--mod-border);
  }
  .action-group > button {
    flex: 1 1 9rem;
  }
  p,
  pre {
    margin: 0;
  }
  pre {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    max-height: 14rem;
    overflow: auto;
    padding: 0.65rem;
    background: var(--mod-bg);
    font-size: 0.8rem;
    line-height: 1.5;
  }
</style>
