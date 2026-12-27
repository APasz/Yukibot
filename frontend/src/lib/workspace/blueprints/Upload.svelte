<script lang="ts">
  import Icon from '../../Icon.svelte';
  import FileLine from './FileLine.svelte';
  import { extensions, filePart, review, type Blueprint } from './catalogue';
  import type { Snippet } from 'svelte';

  let {
    rows,
    files,
    change,
    blocked,
    writing,
    submit,
    close,
    feedback,
  }: {
    rows: readonly Blueprint[];
    files: readonly File[];
    change: (files: File[]) => void;
    blocked: boolean;
    writing: boolean;
    submit: () => void;
    close: () => void;
    feedback: Snippet;
  } = $props();
  let picker: HTMLInputElement;
  let dragging = $state(false);
  const issue = $derived(review(files, rows));
  const pair = $derived(files.length === 2);

  function choose(list: FileList | null) {
    dragging = false;
    if (!writing && list?.length) change(Array.from(list));
  }
</script>

<div class="body" data-dialog-draft={files.length > 0}>
  <strong><Icon name="folder" />Shared blueprints <small>All linked sessions</small></strong>
  <p>Choose one <b>.sbp</b> module and an optional <b>.sbpcfg</b> file with the same name.</p>
  <input
    hidden
    type="file"
    bind:this={picker}
    multiple
    accept={extensions}
    onchange={(event) => {
      choose(event.currentTarget.files);
      event.currentTarget.value = '';
    }}
  />
  {#if !files.length}
    <button
      class="drop"
      class:dragging
      disabled={writing}
      onclick={() => picker.click()}
      ondragover={(event) => {
        event.preventDefault();
        dragging = true;
      }}
      ondragleave={() => (dragging = false)}
      ondrop={(event) => {
        event.preventDefault();
        choose(event.dataTransfer?.files ?? null);
      }}
    >
      <Icon name="upload" />Choose files or drop them here
      <small>One module · Up to two files</small>
    </button>
  {:else}
    <div class="selected">
      {#each files.slice(0, 2) as file}
        <FileLine label={file.name} size={file.size} part={filePart(file)} />
      {/each}
      <div class="review">
        <span class:invalid={!!issue} role="status">
          <Icon name={issue ? 'alert' : 'check'} />{issue ?? (pair ? 'Names match' : 'Module only')}
        </span>
        <button disabled={writing} onclick={() => change([])}>Change files</button>
      </div>
    </div>
  {/if}
  {@render feedback()}
</div>
<div class="action-group">
  <button disabled={writing} onclick={close}>Cancel</button>
  <button class="primary" disabled={blocked || !files.length || !!issue} onclick={submit}>
    <Icon name={writing ? 'spinner' : 'upload'} spin={writing} />{writing
      ? 'Uploading…'
      : pair
        ? 'Upload both files'
        : 'Upload module'}
  </button>
</div>

<style>
  .body {
    display: grid;
    gap: 16px;
    padding: 16px;
    grid-template-columns: minmax(0, 1fr);
    font-size: 13px;
  }
  p {
    margin: 0;
    color: var(--mod-muted);
  }
  b {
    color: var(--mod-text);
  }
  strong,
  .review,
  span {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }
  strong {
    flex-wrap: wrap;
  }
  small {
    font-weight: 400;
    font-size: 12px;
    color: var(--mod-muted);
  }
  strong small {
    margin-left: auto;
  }
  .drop {
    display: grid;
    justify-items: center;
    align-content: center;
    gap: 10px;
    min-height: 165px;
    white-space: normal;
    background: var(--mod-accent-faint);
    border: 1px dashed var(--mod-accent-border-strong);
  }
  .drop.dragging {
    background: var(--mod-accent-wash);
  }
  .drop :global(.icon) {
    width: 28px;
    height: 28px;
    color: var(--mod-accent-text);
  }
  .selected {
    border: 1px solid var(--mod-border);
  }
  .review {
    padding: 10px;
    justify-content: space-between;
    flex-wrap: wrap;
    font-size: 12px;
  }
  span {
    color: var(--mod-positive);
  }
  .invalid {
    color: var(--mod-warning);
  }
  .action-group {
    border-width: 1px 0 0;
  }
</style>
