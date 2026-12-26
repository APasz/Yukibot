<script lang="ts">
  import Icon from '../../Icon.svelte';
  let { step }: { step: 0 | 1 | 2 } = $props();
</script>

<ol aria-label="Update steps">
  {#each ['Release', 'Review', 'Result'] as label, i}
    <li aria-current={step === i ? 'step' : undefined}>
      {#if i < step}<Icon name="check" />{:else}<span>{i + 1}</span>{/if}
      <span>{label}</span>
    </li>
  {/each}
</ol>

<style>
  ol {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    padding: 0;
    margin: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  li {
    display: flex;
    gap: 7px;
    align-items: center;
    padding: 0 clamp(6px, 2vw, 12px);
    font-size: 0.75rem;
    font-weight: 700;
    color: var(--mod-muted);
    border-inline-end: 1px solid var(--mod-border);
    min-height: 40px;
  }
  li[aria-current] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-surface);
    box-shadow: inset 0 2px var(--mod-accent);
  }
</style>
