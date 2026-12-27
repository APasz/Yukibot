<script lang="ts" module>
  import Icon, { type IconName } from './Icon.svelte';
  import type { ReleaseKind } from './releases';
  const releaseIndicators: Record<ReleaseKind, { icon: IconName; description: string }> = {
    stable: {
      icon: 'shield-check',
      description: 'Stable branch: follows the current stable release.',
    },
    experimental: {
      icon: 'alert',
      description: 'Experimental branch: follows experimental or beta releases.',
    },
    pinned: { icon: 'pin', description: 'Pinned to a specific version branch.' },
    named: { icon: 'branch', description: 'Uses the selected release branch.' },
  };
</script>

<script lang="ts">
  let {
    kind,
    hintId,
    compact = false,
  }: { kind: ReleaseKind; hintId?: string; compact?: boolean } = $props();
  const releaseIndicator = $derived(releaseIndicators[kind]);
</script>

<span
  class="release-indicator"
  class:compact
  class:experimental={kind === 'experimental'}
  role="img"
  aria-label={releaseIndicator.description}
  data-tooltip={releaseIndicator.description}
>
  <Icon name={releaseIndicator.icon} />
  {#if hintId}<span class="sr-only" id={hintId}>{releaseIndicator.description}</span>{/if}
</span>

<style>
  .release-indicator {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    width: 24px;
    height: var(--control-height);
    color: var(--mod-muted);
  }
  .compact {
    width: auto;
    height: auto;
  }
  .experimental {
    color: var(--mod-warning-text);
  }
</style>
