<script lang="ts">
  import Icon from './Icon.svelte';
  import type { Message } from './chat';

  let { message, gameIcon }: { message: Message; gameIcon: string | null } = $props();

  // Remember failures across snapshots for this message, without a long-lived URL cache.
  let failed = $state.raw<readonly string[]>();
  const source = $derived(
    available(message.avatar) ??
      available(message.avatar_fallback) ??
      (message.source_kind === 'game' || message.source_kind === 'system'
        ? available(gameIcon)
        : null),
  );

  function available(url: string | null) {
    return url && !failed?.includes(url) ? url : null;
  }
</script>

<span class="avatar" aria-hidden="true">
  {#if source}
    {@const url = source}
    <img
      src={url}
      alt=""
      loading="lazy"
      decoding="async"
      referrerpolicy="no-referrer"
      onerror={() => (failed = [...(failed ?? []), url])}
    />
  {:else}
    <Icon name="paw" />
  {/if}
</span>

<style>
  .avatar {
    width: var(--chat-avatar-size, 20px);
    aspect-ratio: 1;
    flex: none;
    color: var(--source);
  }
  img,
  .avatar :global(.icon) {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
</style>
