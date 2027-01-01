<script lang="ts">
  import EdgeLatch from '../../EdgeLatch.svelte';
  import Icon from '../../Icon.svelte';
  import { resource } from '../../resource.svelte';
  import type { Schema } from './catalogue';
  import type { PackDraft } from './packDraft.svelte';
  import type { Run } from './requests';

  let {
    draft,
    checkFiles,
    configurationChanged,
    publicationBlocked,
    stale,
    onstale,
    run,
  }: {
    draft: PackDraft;
    checkFiles: boolean;
    configurationChanged: boolean;
    publicationBlocked: boolean;
    stale: boolean;
    onstale: () => void;
    run: Run;
  } = $props();

  const id = $props.id();
  const canPreview = $derived(!stale && !configurationChanged && !draft.conflict && !draft.tooLong);
  const preview = resource(
    'changelog preview',
    () => (draft.automatic || checkFiles) && canPreview,
    (signal) => draft.preview(signal, onstale),
  );
  const merged = $derived(canPreview && !preview.failed && !preview.loading ? preview.data : null);
  const status: Record<Schema['LauncherFileStatus'], string> = {
    exact: 'Exact match',
    mismatch: 'Different file',
    unverified: 'Unverified',
    local: 'Local only',
  };
  // Edits to the notes do not change the reviewed mod catalogue.
  const files = $derived(canPreview && !preview.failed ? (preview.data?.launcher_files ?? []) : []);
  const review = $derived.by(() => {
    const warnings: typeof files = [];
    const other: typeof files = [];
    for (const file of files) {
      if (needsReview(file.modrinth) || needsReview(file.curseforge)) warnings.push(file);
      else other.push(file);
    }
    return { count: warnings.length, files: warnings.concat(other) };
  });
  const hasWarnings = $derived(review.count > 0);
  let showFiles = $derived(hasWarnings);
  const release = $derived(draft.automatic ? merged?.changelog : draft.notes);
  const length = $derived(
    draft.automatic && merged ? Array.from(merged.changelog).length : draft.length,
  );
  const ready = $derived(
    canPreview &&
      (!checkFiles || !!merged) &&
      !!release &&
      length <= draft.limit &&
      (!draft.automatic || merged?.automation !== 'unavailable'),
  );

  function needsReview(value: Schema['LauncherFileStatus']) {
    return value === 'mismatch' || value === 'unverified';
  }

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
  <EdgeLatch label="Include automatic changes" bind:checked={draft.automatic} />
  <div class="review">
    {#if configurationChanged}
      <p class="notice warning">Save configuration changes before publishing.</p>
    {:else if checkFiles && preview.failed}
      <p class="notice warning" role="alert">
        Could not check launcher files. Retry before publishing.
      </p>
      <button onclick={() => preview.reload()}>Retry preview</button>
    {:else if checkFiles && preview.loading && !preview.data}
      <p class="muted" role="status">Checking launcher files…</p>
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
    {#if files.length}
      <details bind:open={showFiles} class:warning={hasWarnings}>
        <summary
          >Launcher files ({files.length}){review.count
            ? ' · ' + review.count + ' to review'
            : ''}</summary
        >
        <p>
          Launchers download exact matches. The pack includes the installed JAR if no file matches
          or the Modrinth link is unavailable.
        </p>
        {#if showFiles}
          <div class="files">
            {#each review.files as file (file.name)}
              <div>
                <strong>{file.name}</strong>
                <div>Modrinth · {status[file.modrinth]}</div>
                <div>CurseForge · {status[file.curseforge]}</div>
              </div>
            {/each}
          </div>
        {/if}
      </details>
    {/if}
  </div>
{/if}
<div class="action-group">
  <button disabled={!draft.dirty || draft.tooLong || !!draft.conflict} onclick={save}>
    <Icon name="save" />Save draft
  </button>
  <button
    class="primary"
    disabled={!ready || publicationBlocked}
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
  summary {
    cursor: pointer;
    font-weight: 600;
    padding-block: 6px;
  }
  details.warning summary {
    color: var(--mod-warning-text);
  }
  .files {
    max-height: 14rem;
    overflow: auto;
    overflow-wrap: anywhere;
    font-size: 0.8rem;
  }
  .files > div {
    padding-block: 6px;
    border-bottom: 1px solid var(--mod-border);
  }
  .heading span {
    font-variant-numeric: tabular-nums;
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .heading .over {
    color: var(--mod-warning-text);
  }
  .notes + :global(.latch) {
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
