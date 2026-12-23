<script lang="ts">
  import type { components } from '../generated/api';

  let { update }: { update: components['schemas']['UpdateProgress'] } = $props();
</script>

<div class="update-progress" role="status">
  <span>{update.label}</span>
  <progress max="100" value={update.percent ?? undefined} aria-label={update.label}></progress>
  {#if update.percent != null}<span>{update.percent.toFixed(1)}%</span>{/if}
</div>

<style>
  .update-progress {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 8px 12px;
    color: var(--mod-accent);
    background: var(--mod-card);
  }
  progress {
    flex: 1;
    min-width: 0;
    accent-color: currentColor;
  }
</style>
