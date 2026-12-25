<script lang="ts">
  import type { Change } from './draft.svelte';
  import { files, previewTitles, type Preview } from './model';

  let { changes, preview }: { changes: Change[]; preview?: Preview } = $props();
  let expanded = $state<Partial<Record<keyof Preview['before'], boolean>>>({});
</script>

<section>
  <h3>{preview ? previewTitles[preview.source] : 'Review changes'}</h3>
  {#if preview}
    {@const viewer = import('../configs/Review.svelte')}
    {#if preview.source === 'repair'}
      <p>
        Only missing settings will be filled from the installed defaults. Your edits will stay in
        the draft.
      </p>
    {:else}
      <p>
        Both next-world files will be replaced. This can remove custom settings. The running world
        stays unchanged.
      </p>
      {#if changes.length}<p class="warning">
          Applying this replacement will discard your unsaved changes.
        </p>{/if}
    {/if}
    {#each files as { key, name }}
      {@const original = preview.before[key]}
      {@const text = preview.after[key]}
      {@const same = original === text}
      <div>
        <h4>{name} · {same ? 'Unchanged' : 'Changed'}</h4>
        {#if !same}
          {#await viewer}
            <p role="status">Comparing files…</p>
          {:then module}
            <module.default {original} {text} />
          {:catch}
            <p role="alert">Comparison unavailable. Review the full text below.</p>
          {/await}
        {/if}
        <details bind:open={expanded[key]}>
          <summary>Full text of {name}</summary>
          {#if expanded[key]}
            <div class="pair">
              <label
                >Saved<textarea aria-label={'Saved ' + name} rows="12" readonly value={original}
                ></textarea></label
              >
              <label
                >Proposed<textarea aria-label={'Proposed ' + name} rows="12" readonly value={text}
                ></textarea></label
              >
            </div>
          {/if}
        </details>
      </div>
    {/each}
  {:else}
    <p>These changes apply to the next fresh world.</p>
    <table>
      <thead><tr><th>Setting</th><th>Saved</th><th>Draft</th></tr></thead>
      <tbody>
        {#each changes as change}
          <tr
            ><th scope="row">{change.planet ? change.planet + ' · ' : ''}{change.label}</th><td
              >{change.before}</td
            ><td>{change.after}</td></tr
          >
        {/each}
      </tbody>
    </table>
  {/if}
</section>

<style>
  section {
    display: grid;
    gap: 12px;
    grid-template-columns: minmax(0, 1fr);
    padding: 14px;
    background: #232224;
  }
  p,
  h3 {
    margin: 0;
  }
  h3 {
    font-size: 16px;
  }
  .warning,
  td:last-child {
    color: var(--gold);
  }
  h4 {
    margin: 0;
    color: var(--warm);
    padding: 10px;
    background: var(--steel);
    font-weight: 700;
  }
  summary {
    cursor: pointer;
    color: var(--dim);
    padding: 8px;
  }
  .pair {
    display: grid;
    gap: 10px;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    margin-top: 10px;
  }
  textarea {
    margin-top: 5px;
    white-space: pre;
    overflow: auto;
    font: 12px/1.5 monospace;
  }
  table {
    border-collapse: collapse;
    table-layout: fixed;
    width: 100%;
    text-align: right;
  }
  th,
  td {
    overflow-wrap: anywhere;
    padding: 9px;
    border: 1px solid var(--cut);
    background: var(--steel);
  }
  tr > :first-child {
    width: 46%;
    text-align: left;
  }
  @container generation (max-width:669px) {
    .pair {
      grid-template-columns: minmax(0, 1fr);
    }
    section {
      padding: 8px;
    }
    th,
    td {
      padding: 6px;
    }
  }
</style>
