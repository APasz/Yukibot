<script lang="ts">
  import type { LatencySignal } from './node-status';

  let { signal }: { signal: LatencySignal } = $props();
</script>

<svg
  class="icon"
  viewBox="0 0 24 24"
  stroke={`var(--mod-${signal.tone})`}
  stroke-width="2"
  stroke-linecap="square"
  aria-hidden="true"
>
  {#each ['M4 20v-3', 'M9 20v-7', 'M14 20V9', 'M19 20V5'] as d, index}
    <path {d} class:inactive={index >= signal.bars} />
  {/each}
  {#if signal.failed}<path d="M3 3 21 21" />{/if}
</svg>

<style>
  .inactive {
    stroke: var(--mod-dim);
    stroke-opacity: 0.6;
  }
  @media (prefers-reduced-motion: no-preference) {
    path {
      transition:
        stroke var(--mod-motion-fast),
        stroke-opacity var(--mod-motion-fast);
    }
  }
</style>
