<script lang="ts" module>
  const sizes = { small: 20, medium: 32, large: 48 };
  export type AppIconSize = keyof typeof sizes | 'fill';
</script>

<script lang="ts">
  import Icon from './Icon.svelte';
  import { appIconSource } from './app-icons';
  import type { InstallProfile } from './installer';

  let {
    scope,
    profile,
    override,
    size = 'medium',
    loading,
  }: {
    scope: string | null | undefined;
    profile?: InstallProfile;
    override?: { src: string; opacity: number };
    size?: AppIconSize;
    loading?: 'eager' | 'lazy';
  } = $props();
  const fallback = $derived(scope ? appIconSource(scope, profile) : null);
  const source = $derived(override?.src ?? fallback);
  // Keep a failed image hidden across recipe refreshes until its URL changes.
  let visibleSource = $derived(source);
  const pixels = $derived(size === 'fill' ? undefined : sizes[size]);
</script>

<span
  class="app-icon"
  class:fill={size === 'fill'}
  style:--app-icon-size={pixels === undefined ? '100%' : `${pixels}px`}
  aria-hidden="true"
>
  {#key source}
    {#if visibleSource}
      <img
        {loading}
        src={visibleSource}
        style:opacity={visibleSource === override?.src ? override.opacity : undefined}
        alt=""
        width={pixels}
        height={pixels}
        decoding="async"
        onerror={(event) => {
          if (event.currentTarget.getAttribute('src') === visibleSource)
            visibleSource = visibleSource === override?.src ? fallback : null;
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
  .fill {
    position: relative;
  }
  .fill img,
  .fill :global(.icon) {
    position: absolute;
    inset: 0;
    object-fit: cover;
  }
</style>
