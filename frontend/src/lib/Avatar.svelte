<script lang="ts">
  import type { Snippet } from 'svelte';
  import { imageSource } from './image-source.svelte';

  let {
    src,
    class: className,
    loading,
    children,
  }: {
    src: string | null | undefined;
    class?: string;
    loading?: 'eager' | 'lazy';
    children?: Snippet;
  } = $props();
  const image = imageSource(() => src);
</script>

{#if image.src}
  <img
    class={className}
    src={image.src}
    alt=""
    {loading}
    referrerpolicy="no-referrer"
    onerror={image.failed}
  />
{:else}
  {@render children?.()}
{/if}
