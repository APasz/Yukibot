<script lang="ts">
  import { tick } from 'svelte';
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import Artwork from './Artwork.svelte';
  import { pageSize, type Blueprint } from './catalogue';

  let {
    shown,
    count,
    selected,
    offset = $bindable(),
    choose,
  }: {
    shown: readonly Blueprint[];
    count: number;
    selected?: Blueprint;
    offset: number;
    choose: (row: Blueprint) => void;
  } = $props();

  let collection: HTMLElement;

  async function navigate(delta: number) {
    offset += delta;
    await tick();
    collection.scrollIntoView({ block: 'start' });
    collection.querySelector<HTMLButtonElement>('.tile')?.focus({ preventScroll: true });
  }
</script>

<section bind:this={collection} aria-label="Blueprint library">
  <div class="tiles">
    {#each shown as row (row.id)}
      <button class="tile" aria-pressed={selected === row} onclick={() => choose(row)}>
        <Artwork icon={row.icon} />
        <span class="label">
          <strong>{row.title}</strong>
          <span class="meta">
            <span class:paired={!!row.config_file}>
              <Icon name={row.config_file ? 'link' : 'document'} />{row.config_file
                ? 'Paired'
                : 'Module only'}
            </span>
            · {bytes(row.totalBytes)}
            {#if row.ownership_conflict || row.config_file?.ownership_conflict}
              <span class="conflict"><Icon name="alert" />Ownership conflict</span>
            {/if}
          </span>
        </span>
      </button>
    {/each}
  </div>
  <footer>
    <span aria-live="polite">{offset + 1}–{offset + shown.length} of {count}</span>
    <button aria-label="Previous page" disabled={!offset} onclick={() => navigate(-pageSize)}
      ><Icon name="arrow-left" /></button
    >
    <button
      aria-label="Next page"
      disabled={offset + pageSize >= count}
      onclick={() => navigate(pageSize)}><Icon name="arrow-right" /></button
    >
  </footer>
</section>

<style>
  section {
    scroll-margin-top: var(--panel-scroll-margin);
    border: 1px solid var(--mod-border);
    container: collection / inline-size;
    min-width: 0;
  }
  .tiles {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 1px;
    background: var(--mod-border);
  }
  .tile {
    align-items: stretch;
    justify-content: start;
    gap: 0;
    border: none;
    min-height: 84px;
    background: var(--mod-card);
    text-align: left;
    padding: 0;
    white-space: normal;
    scroll-margin-top: var(--panel-scroll-margin);
  }
  .tile:last-child:nth-child(odd) {
    grid-column: 1 / -1;
  }
  .label {
    display: flex;
    min-width: 0;
    flex-direction: column;
    align-items: flex-start;
    justify-content: center;
    gap: 6px;
    padding: 11px 13px;
  }
  strong {
    font-size: 14px;
    overflow-wrap: anywhere;
  }
  .meta,
  .meta span,
  footer {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--mod-muted);
    font-size: 12px;
    font-weight: 400;
  }
  .meta {
    flex-wrap: wrap;
  }
  .meta .paired {
    color: var(--mod-positive);
  }
  .meta .conflict {
    color: var(--mod-warning);
  }
  .meta :global(.icon) {
    width: 15px;
    height: 15px;
  }
  .paired :global(.icon) {
    transform: rotate(-42deg);
  }
  .tile[aria-pressed='true'] {
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
  }
  .tile[aria-pressed='true']:not(:focus-visible) {
    outline: 1px solid var(--mod-accent-border-strong);
    outline-offset: -1px;
  }
  footer {
    border-top: 1px solid var(--mod-border);
    background: var(--mod-card-2);
    gap: 0;
  }
  footer span {
    margin-right: auto;
    padding: 10px 14px;
  }
  footer button {
    padding: 0;
    width: 44px;
    border-width: 0 0 0 1px;
    border-color: var(--mod-border);
  }
  @container collection (max-width:600px) {
    .tiles {
      grid-template-columns: minmax(0, 1fr);
      --thumbnail-width: 70px;
    }
    .tile {
      min-height: 72px;
    }
  }
</style>
