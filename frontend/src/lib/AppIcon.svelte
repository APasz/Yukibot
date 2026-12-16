<script lang="ts" module>
  const sizes = { small: 20, medium: 32, large: 48 };
  export type AppIconSize = keyof typeof sizes;
</script>

<script lang="ts">
  import Icon from './Icon.svelte';
  import { appIconSource } from './app-icons';

  let { scope, size = 'medium' }: { scope: string; size?: AppIconSize } = $props();
  const source = $derived(appIconSource(scope));
  const pixels = $derived(sizes[size]);
  let failedSource = $state<string | null>(null);
</script>

<span class="app-icon" style:--app-icon-size={`${pixels}px`} aria-hidden="true">
  {#key source}
    {#if source && source !== failedSource}
      <img
        src={source}
        alt=""
        width={pixels}
        height={pixels}
        decoding="async"
        onerror={(event) => {
          const failed = event.currentTarget.getAttribute('src');
          if (failed === source) failedSource = failed;
        }}
      />
    {:else}
      <Icon name="gamepad" />
    {/if}
  {/key}
</span>

<style>
  .app-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    width: var(--app-icon-size);
    height: var(--app-icon-size);
    color: var(--mod-muted);
  }
  img,
  .app-icon :global(.icon) {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
</style>
