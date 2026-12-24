<script lang="ts">
  import Icon from '../../Icon.svelte';
  import { releaseLabel } from './model';

  type Version = { value?: number | string | null; branch?: string | null };
  let {
    before,
    after,
    result = false,
  }: { before: Version; after: Version; result?: boolean } = $props();
</script>

<div class="pair">
  {#each [before, after] as version, i}
    <section>
      <b>{result ? (i ? 'Installed now' : 'Previous') : i ? 'Target' : 'Installed'}</b>
      <strong>{releaseLabel(version.value)}</strong>
      {#if version.branch !== undefined}
        <span><Icon name="branch" />{version.branch || 'Unknown'}</span>
      {/if}
    </section>
  {/each}
  <i><Icon name="arrow-right" /></i>
</div>

<style>
  .pair {
    position: relative;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    border-bottom: 1px solid var(--mod-border);
    color: var(--mod-muted);
  }
  section {
    display: grid;
    gap: 6px;
    align-content: start;
    padding: 16px 20px 16px 14px;
    background: var(--mod-bg);
  }
  section + section {
    padding-inline: 22px 12px;
    border-left: 1px solid var(--mod-border);
    background: var(--mod-accent-wash);
  }
  b {
    font-size: 0.75rem;
  }
  strong {
    font-size: clamp(0.92rem, 3.8vw, 1.125rem);
    color: var(--mod-text);
    letter-spacing: -0.02em;
  }
  section + section strong,
  i {
    color: var(--mod-accent-text);
  }
  span,
  i {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  i {
    position: absolute;
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    padding: 4px;
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-card-2);
  }
  @media (max-width: 450px) {
    section {
      padding: 12px;
    }
    section + section {
      padding-left: 17px;
    }
    span {
      font-size: 0.7rem;
    }
    span :global(.icon) {
      display: none;
    }
    i {
      padding: 2px;
    }
  }
</style>
