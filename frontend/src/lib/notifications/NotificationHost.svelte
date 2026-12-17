<script lang="ts">
  import { onMount, type Snippet } from 'svelte';
  import NotificationCard from './NotificationCard.svelte';
  import NotificationHistory from './NotificationHistory.svelte';
  import type { NotificationCenter, NotificationView } from './center';

  let {
    center,
    content,
    style,
    onBottomInsetChange,
  }: {
    center: NotificationCenter;
    content?: Snippet<[NotificationView]>;
    style?: string;
    onBottomInsetChange?: (inset: number) => void;
  } = $props();
  let layer: HTMLDivElement;
  let stack = $state<HTMLElement>();
  let stackHeight = $state(0);

  $effect(() => {
    const inset =
      stack && $center.visible.length && $center.settings.position.startsWith('bottom')
        ? stackHeight + parseFloat(getComputedStyle(stack).bottom)
        : 0;
    onBottomInsetChange?.(inset);
    return () => onBottomInsetChange?.(0);
  });

  $effect(() => {
    const current = center;
    const visibility = (): void => {
      current.pauseAll('document-hidden', document.hidden);
      if (document.hidden) current.flushHistory();
    };
    visibility();
    const detach = current.attach();
    const pagehide = (): void => current.flushHistory();
    document.addEventListener('visibilitychange', visibility);
    window.addEventListener('pagehide', pagehide);
    return () => {
      document.removeEventListener('visibilitychange', visibility);
      window.removeEventListener('pagehide', pagehide);
      detach();
      current.pauseAll('document-hidden', false);
    };
  });

  onMount(() => {
    // Popovers escape clipping; parenting inside the active modal keeps actions outside its inert area.
    const placeLayer = (): void => {
      const dialogs = [...document.querySelectorAll<HTMLDialogElement>('dialog:modal')];
      const active =
        dialogs.find((dialog) => dialog.contains(document.activeElement)) ?? dialogs.at(-1);
      const parent = active ?? document.body;
      if (layer.parentElement !== parent) parent.append(layer);
      if (!layer.matches(':popover-open')) layer.showPopover();
    };
    placeLayer();
    const observer = new MutationObserver((mutations) => {
      if (
        !layer.isConnected ||
        mutations.some(
          (mutation) =>
            mutation.type === 'attributes' && mutation.target instanceof HTMLDialogElement,
        )
      )
        placeLayer();
    });
    observer.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['open'],
    });
    const focusChanged = (): void => {
      const parent = document.activeElement?.closest('dialog:modal') ?? document.body;
      if (layer.parentElement !== parent) placeLayer();
    };
    document.addEventListener('focusin', focusChanged);
    return () => {
      observer.disconnect();
      document.removeEventListener('focusin', focusChanged);
      layer.remove();
    };
  });
</script>

<div class="notification-layer" popover="manual" bind:this={layer} {style}>
  <div class="sr-only" aria-live="polite" aria-atomic="true">
    {#if $center.announcement?.role === 'status'}{#key $center.announcement.sequence}{$center
          .announcement.text}{/key}{/if}
  </div>
  <div class="sr-only" aria-live="assertive" aria-atomic="true">
    {#if $center.announcement?.role === 'alert'}{#key $center.announcement.sequence}{$center
          .announcement.text}{/key}{/if}
  </div>
  <section
    class="notification-stack"
    bind:this={stack}
    bind:clientHeight={stackHeight}
    data-position={$center.settings.position}
    aria-label="Notifications"
    tabindex="-1"
  >
    {#each $center.visible as notification (notification.id)}<NotificationCard
        {center}
        {notification}
        {content}
      />{/each}
    {#if $center.visible.length}
      <button class="history-link" onclick={() => center.openHistory()}
        >{`${$center.queued ? `${$center.queued} queued · ` : ''}Notification history`}</button
      >
    {/if}
  </section>
</div>
{#if $center.history_open}<NotificationHistory {center} />{/if}

<style>
  .notification-layer {
    position: fixed;
    inset: 0;
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    max-width: none;
    max-height: none;
    border: 0;
    background: transparent;
    color: var(--mod-text);
    pointer-events: none;
    overflow: visible;
  }
  .notification-layer::backdrop {
    pointer-events: none;
    background: transparent;
  }
  .notification-stack {
    position: fixed;
    display: grid;
    gap: var(--notification-gap, 8px);
    width: min(
      var(--notification-width, 420px),
      calc(
        100% - 2 * var(--notification-inset, 16px) - env(safe-area-inset-left, 0px) -
          env(safe-area-inset-right, 0px)
      )
    );
    max-height: calc(
      100dvh - 2 * var(--notification-inset, 16px) - env(safe-area-inset-top, 0px) -
        env(safe-area-inset-bottom, 0px)
    );
    overflow-y: auto;
    overscroll-behavior: contain;
    outline: none;
  }
  .notification-stack[data-position^='bottom'] {
    bottom: calc(var(--notification-inset, 16px) + env(safe-area-inset-bottom, 0px));
  }
  .notification-stack[data-position^='top'] {
    top: calc(var(--notification-inset, 16px) + env(safe-area-inset-top, 0px));
  }
  .notification-stack[data-position$='center'] {
    left: calc(50% + (env(safe-area-inset-left, 0px) - env(safe-area-inset-right, 0px)) / 2);
    transform: translateX(-50%);
  }
  .notification-stack[data-position$='left'] {
    left: calc(var(--notification-inset, 16px) + env(safe-area-inset-left, 0px));
  }
  .notification-stack[data-position$='right'] {
    right: calc(var(--notification-inset, 16px) + env(safe-area-inset-right, 0px));
  }
  .history-link {
    justify-self: center;
    pointer-events: auto;
    min-height: 28px;
    padding: 2px 10px;
    font-size: 0.68rem;
    color: var(--mod-muted);
    background: var(--mod-card);
    border-color: var(--mod-border);
  }
</style>
