<script lang="ts">
  import { onMount, type Snippet } from 'svelte';
  import NotificationCard from './NotificationCard.svelte';
  import NotificationHistory from './NotificationHistory.svelte';
  import type { NotificationCenter, NotificationView } from './center';
  import { notificationReflow } from './motion';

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
  const enterFromTop = $derived($center.settings.position.startsWith('top'));

  $effect(() => {
    const inset =
      stack &&
      !$center.history_open &&
      $center.visible.length &&
      $center.settings.position.startsWith('bottom')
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
    // The innermost modal owns focus, and fullscreen elements sit above earlier popovers.
    const focusedModal = () => document.activeElement?.closest('dialog:modal');
    const baseLayer = () => document.fullscreenElement ?? document.body;
    const placeLayer = (): void => {
      const parent =
        focusedModal() ?? [...document.querySelectorAll('dialog:modal')].at(-1) ?? baseLayer();
      if (layer.parentElement !== parent) parent.append(layer);
      if (!layer.matches(':popover-open')) layer.showPopover();
      // Only a temporary host can disappear. Ignore live feed DOM churn on the page.
      observer.observe(document.body, {
        subtree: true,
        childList: parent !== document.body,
        attributeFilter: ['open'],
      });
    };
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
    placeLayer();
    const focusChanged = (): void => {
      if (layer.parentElement !== (focusedModal() ?? baseLayer())) placeLayer();
    };
    document.addEventListener('focusin', focusChanged);
    document.addEventListener('fullscreenchange', placeLayer);
    return () => {
      observer.disconnect();
      document.removeEventListener('focusin', focusChanged);
      document.removeEventListener('fullscreenchange', placeLayer);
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
    hidden={$center.history_open}
    bind:this={stack}
    bind:clientHeight={stackHeight}
    data-position={$center.settings.position}
    aria-label="Notifications"
    tabindex="-1"
  >
    <div class="notification-scroll">
      {#each $center.history_open ? [] : $center.visible as notification (notification.id)}
        <div animate:notificationReflow>
          <NotificationCard {center} {notification} {content} {enterFromTop} />
        </div>
      {/each}
    </div>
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
    --notification-overflow-space: 16px;
    position: fixed;
    display: grid;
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
    outline: none;
  }
  .notification-scroll {
    display: grid;
    gap: var(--notification-gap, 8px);
    min-height: 0;
    max-height: inherit;
    box-sizing: content-box;
    /* Leave room for entrances and shadows inside the scroll boundary. */
    margin: calc(-1 * var(--notification-overflow-space));
    padding: var(--notification-overflow-space);
    overflow-y: auto;
    overscroll-behavior: contain;
  }
  .notification-stack[hidden] {
    display: none;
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
</style>
