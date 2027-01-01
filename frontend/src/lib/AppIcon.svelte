<script lang="ts" module>
  const sizes = { small: 20, medium: 32, large: 48 };
  export type AppIconSize = keyof typeof sizes | 'fill';
</script>

<script lang="ts">
  import Icon from './Icon.svelte';
  import { appIconSource, type MinecraftLoader } from './app-icons';
  import { imageSource } from './image-source.svelte';
  import type { InstallProfile } from './installer';

  let {
    scope,
    profile,
    software,
    override,
    size = 'medium',
    loading,
  }: {
    scope: string | null | undefined;
    profile?: InstallProfile;
    software?: MinecraftLoader | null;
    override?: { src: string; opacity: number };
    size?: AppIconSize;
    loading?: 'eager' | 'lazy';
  } = $props();
  const image = imageSource(
    () => override?.src,
    () => (scope ? appIconSource(scope, profile, software) : null),
  );
  const pixels = $derived(size === 'fill' ? undefined : sizes[size]);
</script>

<span
  class="app-icon"
  class:fill={size === 'fill'}
  style:--app-icon-size={pixels === undefined ? '100%' : `${pixels}px`}
  aria-hidden="true"
>
  {#key image.src}
    {#if image.src}
      <img
        {loading}
        src={image.src}
        style:opacity={image.src === override?.src ? override.opacity : undefined}
        alt=""
        width={pixels}
        height={pixels}
        decoding="async"
        onerror={image.failed}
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
